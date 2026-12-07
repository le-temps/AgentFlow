import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agentflow import engine, knowledge, store


@asynccontextmanager
async def lifespan(_app):
    store.init()
    store.run("UPDATE tasks SET status='paused' WHERE status='running'")
    yield


app = FastAPI(title="AgentFlow", version="0.1.0", lifespan=lifespan)
WEB = Path(__file__).resolve().parents[3] / "frontend" / "dist"
if (WEB / "assets").exists():
    app.mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets")


class Name(BaseModel):
    name: str


class FolderInput(BaseModel):
    name: str
    parent_id: str | None = None


class Goal(BaseModel):
    goal: str
    require_plan_approval: bool = False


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
    return store.rows("SELECT id,folder_id,name,created_at FROM documents ORDER BY created_at DESC")


@app.post("/api/documents")
async def upload(file: UploadFile = File(...), folder_id: str | None = Form(None)):
    try:
        doc_id = knowledge.add_document(folder_id or None, file.filename or "", await file.read())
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
    return store.rows("SELECT id,goal,status,created_at FROM tasks ORDER BY created_at DESC")


@app.post("/api/tasks")
def create_task(data: Goal):
    return {"id": engine.create(data.goal, data.require_plan_approval)}


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    return item


@app.get("/api/tasks/{task_id}/events")
def events(task_id: str):
    return store.rows("SELECT * FROM events WHERE task_id=? ORDER BY id", (task_id,))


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
    if item["status"] in {"queued", "running"}:
        raise HTTPException(409, "Wait for the current turn to finish")
    store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
              (store.new_id(), task_id, data.goal))
    store.run("UPDATE tasks SET goal=?,plan='[]',cursor=0,result='',plan_approved=0 WHERE id=?",
              (data.goal, task_id))
    engine.resume(task_id)
    return {"ok": True}
