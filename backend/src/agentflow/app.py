import asyncio
import io
import json
import os
import threading
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agentflow import engine

from agentflow.adapters import dsh_bridge, dsh_client_modules, dsh_host

from agentflow.delegation import worker_jobs

from agentflow.infra import workspace

from agentflow.memory import agent_memory, goal as goal_domain

from agentflow.persistence import store

from agentflow.retrieval import knowledge

from agentflow.runtime import compaction, python_harness

from agentflow.scheduling import project_monitor, schedule


async def _run_schedules():
    while True:
        try:
            for item in schedule.due():
                task_id = engine.create(item["prompt"], mode="agent")
                schedule.claim(item["id"], item["next_run_at"], task_id)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Scheduled task dispatch failed")
        try:
            await asyncio.to_thread(project_monitor.process_due)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Project monitor dispatch failed")
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(_app):
    store.init()
    store.run("UPDATE tasks SET status='paused' WHERE status='running'")
    store.run("UPDATE worker_jobs SET status='interrupted',updated_at=CURRENT_TIMESTAMP "
              "WHERE status IN ('queued','running')")
    store.run("UPDATE document_imports SET status='interrupted',error='服务重启，导入中断' "
              "WHERE status='pending'")
    dsh.load_sessions()
    scheduler = asyncio.create_task(_run_schedules())
    try:
        yield
    finally:
        scheduler.cancel()
        try:
            await scheduler
        except asyncio.CancelledError:
            pass


app = FastAPI(title="AgentFlow", version="0.1.0", lifespan=lifespan)

dsh = dsh_host.DshHost(cwd=str(Path.cwd()))
dsh._run_prompt = dsh_bridge.make_run_prompt(dsh, python_harness)
dsh._run_worker = dsh._run_prompt
dsh._build_tools = lambda session_id: engine._personal_tools(session_id, "public")
engine._dsh_worker_wakeup = dsh.schedule_worker_result
_OWN_WEB = Path(__file__).resolve().parents[3] / "frontend" / "dist"
_DSH_DIST = os.getenv("AGENTFLOW_DSH_DIST") or str(dsh_client_modules.DSH_ROOT / "apps" / "web" / "dist")
_SERVING_DSH = bool(_DSH_DIST) and Path(_DSH_DIST).is_dir()
WEB = Path(_DSH_DIST) if _SERVING_DSH else _OWN_WEB
if (WEB / "assets").exists():
    app.mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets")
if (_OWN_WEB / "assets").exists():
    app.mount("/agentflow/assets", StaticFiles(directory=_OWN_WEB / "assets"), name="agentflow-assets")


def _check_level(level: str) -> None:
    if level not in knowledge.ACCESS_LEVELS:
        raise HTTPException(422, f"Unknown access level: {level}")


def _check_model_name(name: str | None) -> None:
    if name is not None and (not name.strip() or len(name) > 120 or any(ord(ch) < 32 for ch in name)):
        raise HTTPException(422, "Model name must be 1–120 printable characters")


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
    workspace_id: str = "agentflow"
    model_name: str | None = None
    permission_mode: str = "ask"


class WorkspaceInput(BaseModel):
    name: str
    path: str


class ScheduleInput(BaseModel):
    title: str
    prompt: str
    run_at: str
    repeat: str = "once"


class ScheduleAction(BaseModel):
    action: str


class ProjectMonitorInput(BaseModel):
    title: str
    workspace_id: str
    conversation_id: str
    interval_minutes: int = 60


class PlanDecision(BaseModel):
    plan: list[str] | None = None


class RerouteInput(BaseModel):
    plan: list[str]
    reason: str = "User changed the plan"


@app.get("/")
def index():
    if not (WEB / "index.html").exists():
        raise HTTPException(503, "Frontend not built. Run scripts/start.py")
    if _SERVING_DSH:
        html = (WEB / "index.html").read_text(encoding="utf-8")
        graph = dsh_client_modules.compose_graph()
        html = dsh_client_modules.inject_manifest(html, graph)
        return HTMLResponse(html)
    return FileResponse(WEB / "index.html")


@app.get("/agentflow/")
def agentflow_panel():
    """Render the existing AgentFlow workspace inside DSH's central panel."""
    index_path = _OWN_WEB / "index.html"
    if not index_path.is_file():
        raise HTTPException(503, "AgentFlow frontend not built. Run npm run build in frontend/")
    html = index_path.read_text(encoding="utf-8").replace('"/assets/', '"/agentflow/assets/')
    compact = "<style>.af-rail{display:none!important}.af-frame{width:100%}</style>"
    return HTMLResponse(html.replace("</head>", compact + "</head>"))


@app.get("/desktop/")
def desktop_workspace():
    """Serve AgentFlow's own complete UI inside its Electron host."""
    index_path = _OWN_WEB / "index.html"
    if not index_path.is_file():
        raise HTTPException(503, "AgentFlow frontend not built. Run npm run build in frontend/")
    html = index_path.read_text(encoding="utf-8").replace('"/assets/', '"/agentflow/assets/')
    return HTMLResponse(html)


@app.get("/plugins/")
def serve_combo(request: Request):
    if not _SERVING_DSH:
        raise HTTPException(404)
    source = request.url.query.split("&rev=", 1)[0].lstrip("?")
    if not source.endswith("/client.js"):
        raise HTTPException(404)
    path = dsh_client_modules.bundle_path(source[:-len("/client.js")])
    if path is None:
        raise HTTPException(404)
    return FileResponse(path, media_type="text/javascript")


@app.get("/plugins/{pkg_path:path}")
def serve_bundle(pkg_path: str):
    if not _SERVING_DSH or "/" not in pkg_path:
        raise HTTPException(404)
    pkg_name, file_name = pkg_path.rsplit("/", 1)
    path = dsh_client_modules.bundle_path(pkg_name, file_name)
    if path is None:
        raise HTTPException(404)
    return FileResponse(path, media_type="text/javascript")


@app.get("/favicon.svg")
def favicon():
    path = WEB / "favicon.svg"
    return FileResponse(path) if path.exists() else HTTPException(404)


@app.get("/manifest.webmanifest")
def manifest():
    path = WEB / "manifest.webmanifest"
    return FileResponse(path) if path.exists() else HTTPException(404)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/workspace")
def workspace_info():
    return workspace.info()


@app.get("/api/workspaces")
def workspaces():
    return workspace.list_workspaces()


@app.post("/api/workspaces")
def create_workspace(data: WorkspaceInput):
    try:
        return workspace.create(data.name, data.path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/plugins")
def plugins():
    registry = engine._personal_tools("catalog", "public")
    return [{"name": tool.name, "description": tool.description,
             "effect": tool.effect} for tool in registry._tools.values()]


@app.get("/api/schedules")
def schedules():
    return schedule.list_schedules()


@app.post("/api/schedules")
def add_schedule(data: ScheduleInput):
    try:
        return schedule.create_desktop(data.title, data.prompt, data.run_at, data.repeat)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/schedules/{schedule_id}/action")
def schedule_action(schedule_id: str, data: ScheduleAction):
    try:
        return schedule.edit(schedule_id, data.action)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/project-monitors")
def project_monitors():
    return project_monitor.list_monitors()


@app.post("/api/project-monitors")
def create_project_monitor(data: ProjectMonitorInput):
    try:
        return project_monitor.create(data.title, data.workspace_id,
                                      data.conversation_id, data.interval_minutes)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/project-monitors/{monitor_id}/action")
def project_monitor_action(monitor_id: str, data: ScheduleAction):
    try:
        return project_monitor.action(monitor_id, data.action)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/folders")
def folders():
    folders = store.rows("SELECT * FROM folders ORDER BY created_at,name")
    counts = {r["folder_id"]: r["n"] for r in store.rows(
        "SELECT folder_id, count(*) AS n FROM documents "
        "WHERE folder_id IS NOT NULL GROUP BY folder_id")}
    for folder in folders:
        folder["document_count"] = counts.get(folder["id"], 0)
    return folders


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
def documents(folder_id: str | None = None, limit: int = 200, offset: int = 0):
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    where = "WHERE folder_id = ?" if folder_id else ""
    args = (folder_id, limit, offset) if folder_id else (limit, offset)
    rows = store.rows(
        f"SELECT id,folder_id,name,access_level,created_at FROM documents {where} "
        "ORDER BY created_at DESC LIMIT ? OFFSET ?", args)
    total = store.one(
        f"SELECT count(*) AS n FROM documents {where}",
        (folder_id,) if folder_id else ())["n"]
    return {"documents": rows, "total": total}


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: str):
    item = store.one("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not item:
        raise HTTPException(404)
    sections = store.rows(
        "SELECT id,level,title,path FROM sections WHERE document_id=? ORDER BY level,rowid", (doc_id,))
    return {"document": item, "sections": sections}


_ORIGINAL_MIME = {".pdf": "application/pdf", ".md": "text/markdown",
                  ".txt": "text/plain", ".markdown": "text/markdown",
                  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@app.get("/api/documents/{doc_id}/original")
def get_document_original(doc_id: str):
    item = store.one("SELECT id, name, original_ext FROM documents WHERE id=?", (doc_id,))
    if not item:
        raise HTTPException(404)
    ext = (item.get("original_ext") or Path(item["name"]).suffix.lower() or ".txt").lower()
    path = store.DB_PATH.parent / "originals" / f"{doc_id}{ext}"
    if not path.is_file():
        raise HTTPException(404, "Original file not found")
    return FileResponse(path, media_type=_ORIGINAL_MIME.get(ext, "application/octet-stream"),
                        filename=item["name"])


@app.get("/api/documents/{doc_id}/chunk")
def get_chunk_by_location(doc_id: str, location: str):
    chunk = store.one("SELECT body, location FROM chunks WHERE document_id=? AND location=?",
                      (doc_id, location))
    if not chunk:
        raise HTTPException(404)
    return chunk


@app.post("/api/documents")
async def upload(file: UploadFile = File(...), folder_id: str | None = Form(None),
                 access_level: str = Form("public")):
    _check_level(access_level)
    name = file.filename or ""
    content = await file.read()
    import_id = store.create_import(name)
    threading.Thread(target=_run_import,
                     args=(import_id, folder_id or None, name, content, access_level),
                     daemon=True).start()
    return {"import_id": import_id, "status": "pending"}


@app.post("/api/documents/batch")
async def upload_batch(files: list[UploadFile] = File(...),
                       folder_id: str | None = Form(None),
                       access_level: str = Form("public")):
    _check_level(access_level)
    imports = []
    for file in files:
        name = file.filename or ""
        content = await file.read()
        import_id = store.create_import(name)
        threading.Thread(target=_run_import,
                         args=(import_id, folder_id or None, name, content, access_level),
                         daemon=True).start()
        imports.append({"import_id": import_id, "name": name})
    return {"imports": imports}


@app.get("/api/document-imports")
def document_imports(limit: int = 50):
    return {"imports": store.list_imports(limit)}


def _run_import(import_id: str, folder_id, name: str, content: bytes, access_level: str) -> None:
    try:
        doc_id = knowledge.add_document(folder_id, name, content, access_level)
    except Exception as exc:  # noqa: BLE001  surface the failure on the import job
        store.set_import_status(import_id, "failed", error=str(exc))
        return
    store.set_import_status(import_id, "done", document_id=doc_id)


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
    return store.rows("SELECT id,goal,status,mode,route,workspace_id,created_at FROM tasks ORDER BY created_at DESC")


@app.get("/api/models")
def models():
    current = os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    configured = [name.strip() for name in os.getenv("AGENTFLOW_MODEL_CHOICES", "").split(",") if name.strip()]
    return {"current": current, "choices": list(dict.fromkeys([current, *configured]))}


@app.get("/api/agent-activity")
def agent_activity():
    activities, notes = agent_memory.collect()
    return {
        "brief": agent_memory.render_brief(activities, notes),
        "activities": [agent_memory.asdict(a) for a in activities],
        "notes": notes,
        "locations": agent_memory.agent_locations.locations_report(),
        "overrides": agent_memory.agent_locations.overrides_report(),
    }


@app.put("/api/agent-locations")
def set_agent_locations(data: dict):
    return agent_memory.agent_locations.set_overrides(data)


@app.get("/api/agents")
def external_agents_list():
    from agentflow.delegation import agents as agent_registry
    return {"agents": agent_registry.list_agents()}


@app.get("/api/delegations")
def delegation_history(limit: int = 20):
    from agentflow.delegation import agents as agent_registry
    return {"delegations": agent_registry.list_delegations(limit)}


@app.put("/api/agents/enabled")
def set_enabled_agents(data: dict):
    from agentflow.delegation import agents as agent_registry
    names = data.get("agents") if isinstance(data.get("agents"), list) else []
    return {"enabled": agent_registry.set_enabled(names)}


@app.post("/api/agent-activity/sync")
def sync_agent_activity():
    activities, _ = agent_memory.collect()
    return store.agent_activity_record([a.to_row() for a in activities])


@app.get("/api/agent-activity/recent")
def recent_agent_activity(agent: str | None = None, limit: int = 50):
    return store.agent_activity_recent(limit, agent)


@app.post("/api/tasks")
def create_task(data: Goal):
    _check_level(data.access_level)
    _check_model_name(data.model_name)
    if data.permission_mode not in {"read_only", "ask", "full"}:
        raise HTTPException(422, "Unknown permission mode")
    if data.mode not in {"auto", "agent", "chat", "task", "delegate"}:
        raise HTTPException(422, "Unknown mode")
    if not store.one("SELECT id FROM workspaces WHERE id=?", (data.workspace_id,)):
        raise HTTPException(422, "Unknown workspace")
    return {"id": engine.create(data.goal, data.require_plan_approval, data.access_level,
                                 data.mode, data.workspace_id, data.model_name, data.permission_mode)}


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    return item


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: str):
    item = store.one("SELECT status FROM tasks WHERE id=?", (task_id,))
    if not item:
        raise HTTPException(404, "Conversation not found")
    if item["status"] in {"queued", "running", "waiting_approval"}:
        raise HTTPException(409, "Wait for the conversation to finish before deleting it")
    with store.db() as connection:
        connection.execute("DELETE FROM feishu_chats WHERE task_id=?", (task_id,))
        connection.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    dsh.forget_session(task_id)
    return {"ok": True}


@app.get("/api/tasks/{task_id}/goal")
def get_goal(task_id: str):
    if not store.task(task_id):
        raise HTTPException(404)
    return goal_domain.get(task_id)


@app.put("/api/tasks/{task_id}/goal")
def set_goal(task_id: str, data: dict):
    if not store.task(task_id):
        raise HTTPException(404)
    action = str(data.get("action") or "edit")
    current = goal_domain.get(task_id)
    try:
        if current is None:
            if action != "edit":
                raise ValueError("Create a goal before changing its phase")
            result = goal_domain.create(task_id, str(data.get("objective") or ""))
        else:
            result = goal_domain.update(task_id, current["id"], current["revision"], action,
                                        objective=data.get("objective"),
                                        blocked_reason=data.get("blocked_reason"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store.event(task_id, "goal_updated", {"objective": result["objective"], "phase": result["phase"]})
    return result


@app.patch("/api/tasks/{task_id}/permissions")
def set_task_permissions(task_id: str, data: dict):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    if item["status"] in {"queued", "running"}:
        raise HTTPException(409, "Wait for the current turn to finish")
    level = data.get("access_level", item["access_level"])
    approval = data.get("require_plan_approval", bool(item["plan_approval_required"]))
    permission_mode = data.get("permission_mode", item.get("permission_mode", "ask"))
    _check_level(level)
    if not isinstance(approval, bool):
        raise HTTPException(422, "require_plan_approval must be a boolean")
    if permission_mode not in {"read_only", "ask", "full"}:
        raise HTTPException(422, "Unknown permission mode")
    store.run("UPDATE tasks SET access_level=?,plan_approval_required=?,permission_mode=? WHERE id=?",
              (level, int(approval), permission_mode, task_id))
    store.event(task_id, "permissions_updated", {"access_level": level,
                                                 "require_plan_approval": approval,
                                                 "permission_mode": permission_mode})
    return {"access_level": level, "require_plan_approval": approval,
            "permission_mode": permission_mode}


@app.put("/api/tasks/{task_id}/model")
def set_task_model(task_id: str, data: dict):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    if item["status"] in {"queued", "running"}:
        raise HTTPException(409, "Wait for the current turn to finish")
    name = data.get("model_name")
    if not isinstance(name, str):
        raise HTTPException(422, "model_name must be a string")
    _check_model_name(name)
    store.run("UPDATE tasks SET model_name=? WHERE id=?", (name.strip(), task_id))
    store.event(task_id, "model_changed", {"model_name": name.strip()})
    return {"model_name": name.strip()}


@app.post("/api/tasks/{task_id}/compact")
def compact_task(task_id: str):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    if item["status"] in {"queued", "running"}:
        raise HTTPException(409, "Wait for the current turn to finish")
    messages = item["messages"]
    summary_through = max(0, min(int(item.get("conversation_summary_through") or 0), len(messages)))
    pending = messages[summary_through:]
    config = compaction.CompactionConfig.from_env()
    # Manual /compact condenses immediately (even below the pressure threshold),
    # keeping the newest two messages verbatim and folding the rest.
    summary, recent = compaction.recover_from_overflow(
        python_harness.OpenAIModelGateway(item.get("model_name")), pending,
        item["conversation_summary"], config)
    if len(recent) == len(pending):
        return {"compacted": False, "summary": item["conversation_summary"]}
    next_through = len(messages) - len(recent)
    store.run("UPDATE tasks SET conversation_summary=?,conversation_summary_through=? WHERE id=?",
              (summary, next_through, task_id))
    store.event(task_id, "context_compacted", {"message_count": next_through, "summary_length": len(summary)})
    return {"compacted": True, "summary": summary}


@app.get("/api/tasks/{task_id}/export")
def export_task(task_id: str):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    events = store.rows("SELECT id,kind,payload,created_at FROM events WHERE task_id=? ORDER BY id", (task_id,))
    transcript = [f"# {item['goal']}", ""]
    for message in item["messages"]:
        transcript.extend([f"## {'用户' if message['role'] == 'user' else '助手' if message['role'] == 'assistant' else message['role']}", "", message["body"], ""])
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("conversation.md", "\n".join(transcript))
        zipped.writestr("events.json", json.dumps(events, ensure_ascii=False, indent=2))
        zipped.writestr("metadata.json", json.dumps({"id": item["id"], "goal": item["goal"],
                                                     "status": item["status"], "model_name": item.get("model_name"),
                                                     "conversation_summary": item["conversation_summary"]},
                                                    ensure_ascii=False, indent=2))
    archive.seek(0)
    return StreamingResponse(archive, media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="agentflow-{task_id}.zip"'})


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
    if not store.one("SELECT id FROM tasks WHERE id=? AND status='waiting_approval'", (task_id,)):
        raise HTTPException(409, "Task is no longer waiting for approval")
    if not store.try_decide_approval(task_id, str(approval_id), decision):
        raise HTTPException(409, "Approval was already decided")
    # Deferred approval: the user's decision resumes the paused turn.
    engine.resume(task_id)
    return {"ok": True}


@app.post("/api/tasks/{task_id}/answer-questions")
def answer_questions(task_id: str, data: dict):
    question_id = data.get("question_id")
    answers = data.get("answers")
    if not question_id or not isinstance(answers, list):
        raise HTTPException(422, "question_id and answers (a list) are required")
    record = store.one("SELECT id FROM user_questions WHERE id=? AND task_id=?",
                       (str(question_id), task_id))
    if not record:
        raise HTTPException(404, "Question set not found")
    store.submit_user_answers(str(question_id), answers)
    return {"ok": True}


@app.get("/api/tasks/{task_id}/questions")
def pending_questions(task_id: str):
    if not store.one("SELECT id FROM tasks WHERE id=?", (task_id,)):
        raise HTTPException(404, "Conversation not found")
    row = store.one("SELECT id,questions FROM user_questions WHERE task_id=? AND answers IS NULL "
                    "ORDER BY created_at DESC,rowid DESC LIMIT 1", (task_id,))
    return {"id": row["id"], "questions": json.loads(row["questions"])} if row else None


@app.post("/api/tasks/{task_id}/feedback")
def record_feedback(task_id: str, data: dict):
    rating = data.get("rating")
    comment = data.get("comment")
    if rating not in {None, "positive", "negative"}:
        raise HTTPException(422, "rating must be 'positive' or 'negative'")
    if comment is not None and not isinstance(comment, str):
        raise HTTPException(422, "comment must be a string")
    if not rating and not comment:
        raise HTTPException(422, "rating or comment is required")
    return store.record_feedback(task_id, rating, comment)


@app.get("/api/settings")
def list_settings():
    return store.setting_list()


@app.put("/api/settings/{key}")
def set_setting(key: str, data: dict):
    if "value" not in data:
        raise HTTPException(422, "value is required")
    return store.setting_set(key, data["value"])


@app.get("/api/credentials")
def list_credentials():
    return store.credential_list()


@app.put("/api/credentials/{name}")
def set_credential(name: str, data: dict):
    if "value" not in data or not isinstance(data["value"], str):
        raise HTTPException(422, "string value is required")
    return store.credential_set(name, data["value"])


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
    engine.cancel(task_id)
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


@app.get("/api/tasks/{task_id}/pending")
def pending_messages(task_id: str):
    if not store.task(task_id):
        raise HTTPException(404)
    return {"messages": store.pending_messages(task_id)}


@app.put("/api/tasks/{task_id}/pending/{message_id}")
def edit_pending_message(task_id: str, message_id: str, data: dict):
    body = data.get("body") if isinstance(data, dict) else None
    if not body or not body.strip():
        raise HTTPException(422, "body required")
    store.update_pending_message(message_id, body.strip())
    return {"ok": True}


@app.delete("/api/tasks/{task_id}/pending/{message_id}")
def delete_pending_message(task_id: str, message_id: str):
    store.delete_pending_message(message_id)
    return {"ok": True}


@app.post("/api/tasks/{task_id}/messages")
def message(task_id: str, data: Goal):
    item = store.task(task_id)
    if not item:
        raise HTTPException(404)
    if data.mode not in {"auto", "agent", "chat", "task", "delegate"}:
        raise HTTPException(422, "Unknown mode")
    try:
        return engine.receive_message(task_id, data.goal, data.mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api")
async def dsh_rpc(request: Request):
    body = await request.json()
    result = dsh.dispatch(str(body.get("method") or ""), body.get("payload"))
    return {"type": "server-response", "rpcId": body.get("rpcId"), "result": result}


@app.post("/api/{namespace}/{method}")
async def dsh_gateway_rpc(namespace: str, method: str, request: Request):
    """DSH's browser carrier posts each Remote method at /api/<namespace>/<method>."""
    body = await request.json()
    args = (body.get("payload") or {}).get("args") or {}
    payload = args.get("request", args) if isinstance(args, dict) else args
    result = dsh.dispatch(f"{namespace}.{method}", payload)
    return {"type": "server-response", "rpcId": body.get("rpcId"), "result": result}


class _WsBridge:
    """Give the thread-based DshHost a sync `send_text` over an async WebSocket."""

    def __init__(self, ws: WebSocket, loop):
        self._ws = ws
        self._loop = loop

    def send_text(self, text: str) -> None:
        asyncio.run_coroutine_threadsafe(self._ws.send_text(text), self._loop)


@app.websocket("/api/events.mux")
async def dsh_mux(ws: WebSocket):
    await ws.accept()
    bridge = _WsBridge(ws, asyncio.get_running_loop())
    dsh.subscribe(bridge)
    try:
        while True:
            await ws.receive_text()
    except Exception:
        pass
    finally:
        dsh.unsubscribe(bridge)


@app.websocket("/api/remote.mux")
async def dsh_remote_mux(ws: WebSocket):
    """Answer DSH's multiplexed stream handshake and opening snapshots."""
    await ws.accept()
    bridge = _WsBridge(ws, asyncio.get_running_loop())
    registered_streams: list[str] = []
    try:
        while True:
            try:
                frame = await ws.receive_json()
            except Exception:
                break
            if frame.get("type") != "open":
                continue
            stream_id = frame.get("streamId")
            endpoint = frame.get("endpoint")
            if not isinstance(stream_id, str) or not stream_id:
                continue
            if endpoint == "$events":
                client_id = dsh.register_remote_client(stream_id, bridge)
                registered_streams.append(stream_id)
                value = {"type": "ready", "clientId": client_id,
                         "host": {"home": str(Path.home())}}
            elif endpoint == "workspace/follow":
                now = datetime.now(timezone.utc).isoformat()
                workspace = {"workspaceId": "agentflow", "path": str(Path.cwd()),
                             "title": "AgentFlow", "sessionIds": list(dsh.sessions),
                             "createdAt": now, "updatedAt": now}
                value = {"type": "baseline", "value": {"items": [workspace],
                         "archivedSessionIds": [], "pinnedSessionIds": []}}
            elif endpoint == "session/control":
                value = {"type": "baseline", "value": {"projections": {}}}
            else:
                await ws.send_json({"type": "error", "streamId": stream_id,
                                    "error": {"code": "gateway/not-found",
                                              "message": f"Unsupported stream: {endpoint}", "details": {}}})
                continue
            await ws.send_json({"type": "item", "streamId": stream_id, "value": value})
    finally:
        for stream_id in registered_streams:
            dsh.unregister_remote_client(stream_id)


@app.websocket("/api/events.host")
async def dsh_host_stream(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            await ws.receive_text()
    except Exception:
        pass
