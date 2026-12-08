import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agentflow import engine, knowledge, store, worker_jobs


@asynccontextmanager
async def lifespan(_app):
    store.init()
    store.run("UPDATE tasks SET status='paused' WHERE status='running'")
    store.run("UPDATE worker_jobs SET status='interrupted',updated_at=CURRENT_TIMESTAMP "
              "WHERE status IN ('queued','running')")
    yield


app = FastAPI(title="AgentFlow", version="0.1.0", lifespan=lifespan)

WEB = Path(__file__).resolve().parents[3] / "frontend" / "dist"
if (WEB / "assets").exists():
    app.mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets")

def _check_level(level: str) -> None:
    if level not in knowledge.ACCESS_LEVELS:
        raise HTTPException(422, f"Unknown access level: {level}")


class Name(BaseModel):
    name: str


class FolderInput(BaseModel):
    name: str
    parent_id: str | None = None


class Goal(BaseModel):
    goal: str
    require_plan_approval: bool = False
    access_level: str = "public"
    mode: str = "auto"


class PlanDecision(BaseModel):
    plan: list[str] | None = None


class RerouteInput(BaseModel):
    plan: list[str]
    reason: str = "User changed the plan"


@app.get("/")
def index():
    if not (WEB / "index.html").exists():
        raise HTTPException(503, "Frontend not built. Run scripts/start.py")
    return FileResponse(WEB / "index.html")


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/folders")
def folders():
    return store.rows("SELECT * FROM folders ORDER BY created_at,name")


@app.post("/api/folders")
def add_folder(data: FolderInput):
    folder_id = store.new_id()
    if data.parent_id and not store.one("SELECT id FROM folders WHERE id=?", (data.parent_id,)):
        raise HTTPException(404, "Parent folder not found")
    store.run("INSERT INTO folders(id,name,parent_id) VALUES(?,?,?)",
              (folder_id, data.name.strip(), data.parent_id))
    return {"id": folder_id}


@app.patch("/api/folders/{folder_id}")
def rename_folder(folder_id: str, data: Name):
    if not store.one("SELECT id FROM folders WHERE id=?", (folder_id,)):
        raise HTTPException(404)
    store.run("UPDATE folders SET name=? WHERE id=?", (data.name.strip(), folder_id))
    return {"ok": True}


@app.delete("/api/folders/{folder_id}")
def delete_folder(folder_id: str):
    if not store.one("SELECT id FROM folders WHERE id=?", (folder_id,)):
        raise HTTPException(404)
    store.run("UPDATE documents SET folder_id=NULL WHERE folder_id=?", (folder_id,))
    store.run("UPDATE folders SET parent_id=NULL WHERE parent_id=?", (folder_id,))
    store.run("DELETE FROM folders WHERE id=?", (folder_id,))
    return {"ok": True}


@app.get("/api/documents")
def documents():
    return store.rows("SELECT id,folder_id,name,access_level,created_at FROM documents ORDER BY created_at DESC")


@app.post("/api/documents")
async def upload(file: UploadFile = File(...), folder_id: str | None = Form(None),
                 access_level: str = Form("public")):
    _check_level(access_level)
    try:
        doc_id = knowledge.add_document(folder_id or None, file.filename or "", await file.read(),
                                        access_level)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": doc_id}


@app.patch("/api/documents/{doc_id}")
def update_document(doc_id: str, data: dict):
    if not store.one("SELECT id FROM documents WHERE id=?", (doc_id,)):
        raise HTTPException(404)
    if "name" in data:
        store.run("UPDATE documents SET name=? WHERE id=?", (str(data["name"]), doc_id))
    if "folder_id" in data:
        if data["folder_id"] and not store.one("SELECT id FROM folders WHERE id=?", (data["folder_id"],)):
            raise HTTPException(404, "Folder not found")
        store.run("UPDATE documents SET folder_id=? WHERE id=?", (data["folder_id"], doc_id))
    if "access_level" in data:
        level = str(data["access_level"])
        _check_level(level)
        store.run("UPDATE documents SET access_level=? WHERE id=?", (level, doc_id))
    return {"ok": True}


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str):
    store.run("DELETE FROM documents WHERE id=?", (doc_id,))
    return {"ok": True}


@app.get("/api/search")
def search(q: str):
    return knowledge.search(q)


@app.get("/api/tasks")
def tasks():
    return store.rows("SELECT id,goal,status,mode,route,created_at FROM tasks ORDER BY created_at DESC")


@app.post("/api/tasks")
def create_task(data: Goal):
    _check_level(data.access_level)
    if data.mode not in {"auto", "agent", "chat", "task"}:
        raise HTTPException(422, "Unknown mode")
    return {"id": engine.create(data.goal, data.require_plan_approval, data.access_level, data.mode)}


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    return item


@app.get("/api/tasks/{task_id}/events")
def events(task_id: str):
    return store.rows("SELECT * FROM events WHERE task_id=? ORDER BY id", (task_id,))


@app.get("/api/tasks/{task_id}/workers")
def workers(task_id: str):
    if not store.one("SELECT id FROM tasks WHERE id=?", (task_id,)):
        raise HTTPException(404)
    return worker_jobs.list_for_task(task_id)


@app.get("/api/tasks/{task_id}/approvals")
def approvals(task_id: str):
    if not store.one("SELECT id FROM tasks WHERE id=?", (task_id,)):
        raise HTTPException(404)
    return store.pending_approvals(task_id)


@app.post("/api/tasks/{task_id}/approve-tool")
def approve_tool(task_id: str, data: dict):
    approval_id = data.get("approval_id")
    decision = data.get("decision")
    if not approval_id or decision not in {"approved", "denied"}:
        raise HTTPException(422, "approval_id and decision ('approved'|'denied') are required")
    record = store.one("SELECT id FROM approvals WHERE id=? AND task_id=?",
                       (str(approval_id), task_id))
    if not record:
        raise HTTPException(404, "Approval not found")
    store.decide_approval(str(approval_id), decision)
    return {"ok": True}


@app.get("/api/tasks/{task_id}/stream")
async def stream(task_id: str, after: int = 0):
    async def generate():
        cursor = after
        while True:
            batch = store.rows("SELECT * FROM events WHERE task_id=? AND id>? ORDER BY id", (task_id, cursor))
            for item in batch:
                cursor = item["id"]
                yield f'id: {cursor}\nevent: update\ndata: {json.dumps(item, ensure_ascii=False)}\n\n'
            await asyncio.sleep(0.5)
    return StreamingResponse(generate(), media_type="text/event-stream")


@app.post("/api/tasks/{task_id}/pause")
def pause(task_id: str):
    store.run("UPDATE tasks SET cancel_requested=1 WHERE id=?", (task_id,))
    return {"ok": True}


@app.post("/api/tasks/{task_id}/resume")
def resume(task_id: str):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    if item["status"] not in {"paused", "failed"}:
        raise HTTPException(409, "Only paused or failed tasks can resume")
    engine.resume(task_id)
    return {"ok": True}


@app.post("/api/tasks/{task_id}/approve-plan")
def approve_plan(task_id: str, data: PlanDecision):
    try:
        engine.approve_plan(task_id, data.plan)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/tasks/{task_id}/reroute")
def reroute(task_id: str, data: RerouteInput):
    try:
        engine.reroute(task_id, data.plan, data.reason)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/tasks/{task_id}/messages")
def message(task_id: str, data: Goal):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    if data.mode not in {"auto", "agent", "chat", "task"}:
        raise HTTPException(422, "Unknown mode")
    try:
        return engine.receive_message(task_id, data.goal, data.mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
