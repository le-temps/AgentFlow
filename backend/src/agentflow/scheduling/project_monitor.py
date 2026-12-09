"""User-submitted, quiet-by-default project progress monitoring.

Only new Git commits and completed AgentFlow tasks count as progress. A check
and its optional conversation message commit together, so a repeated scheduler
tick cannot publish the same observation twice.
"""

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agentflow.infra import workspace
from agentflow.persistence import store


def _utc(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError("now must include a time zone")
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _git(path: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _head(path: Path) -> str | None:
    repo_root = _git(path, "rev-parse", "--show-toplevel")
    if not repo_root or os.path.normcase(str(Path(repo_root).resolve())) != os.path.normcase(str(path.resolve())):
        return None
    return _git(path, "rev-parse", "HEAD")


def _plain(value: str, limit: int = 160) -> str:
    flattened = " ".join(value.split())[:limit]
    return re.sub(r"([\\`*_{}\[\]()#+.!|<>])", r"\\\1", flattened)


def _commits(path: Path, previous: str, current: str) -> list[str]:
    output = _git(path, "log", "--max-count=5", "--format=%h %s", f"{previous}..{current}")
    if not output:
        output = _git(path, "show", "-s", "--format=%h %s", current)
    return [_plain(line) for line in (output or "").splitlines()[:5]]


def _view(monitor_id: str) -> dict:
    item = store.one(
        "SELECT p.*,w.name AS workspace_name,t.goal AS conversation_title "
        "FROM project_monitors p JOIN workspaces w ON w.id=p.workspace_id "
        "JOIN tasks t ON t.id=p.conversation_id WHERE p.id=?", (monitor_id,))
    if item is None:
        raise ValueError("Unknown project monitor")
    item["active"] = bool(item["active"])
    return item


def create(title: str, workspace_id: str, conversation_id: str,
           interval_minutes: int = 60, now: datetime | None = None) -> dict:
    name = title.strip()
    if not name or len(name) > 80:
        raise ValueError("Title must be 1–80 characters")
    if isinstance(interval_minutes, bool) or not isinstance(interval_minutes, int) or not 15 <= interval_minutes <= 1440:
        raise ValueError("Check interval must be 15–1440 minutes")
    target = store.one("SELECT workspace_id FROM tasks WHERE id=?", (conversation_id,))
    if not target or target["workspace_id"] != workspace_id:
        raise ValueError("Choose a conversation in the selected workspace")
    root = workspace.path_for(workspace_id)
    if not root.is_dir():
        raise ValueError("Workspace directory is unavailable")
    latest = store.one(
        "SELECT MAX(e.id) AS id FROM events e JOIN tasks t ON t.id=e.task_id "
        "WHERE t.workspace_id=? AND e.kind='completed'", (workspace_id,))
    monitor_id = store.new_id()
    next_check = _iso(_utc(now) + timedelta(minutes=interval_minutes))
    store.run(
        "INSERT INTO project_monitors"
        "(id,workspace_id,conversation_id,title,interval_minutes,next_check_at,last_commit,last_event_id) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (monitor_id, workspace_id, conversation_id, name, interval_minutes,
         next_check, _head(root), int(latest["id"] or 0)))
    return _view(monitor_id)


def list_monitors() -> list[dict]:
    ids = store.rows("SELECT id FROM project_monitors ORDER BY created_at DESC,id DESC")
    return [_view(row["id"]) for row in ids]


def action(monitor_id: str, choice: str) -> dict:
    _view(monitor_id)
    if choice == "delete":
        store.run("DELETE FROM project_monitors WHERE id=?", (monitor_id,))
        return {"id": monitor_id, "deleted": True}
    if choice not in {"pause", "resume", "check"}:
        raise ValueError("Unknown monitor action")
    if choice == "pause":
        store.run("UPDATE project_monitors SET active=0,updated_at=CURRENT_TIMESTAMP WHERE id=?", (monitor_id,))
    elif choice == "resume":
        store.run("UPDATE project_monitors SET active=1,next_check_at=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (_iso(_utc() + timedelta(minutes=1)), monitor_id))
    else:
        store.run("UPDATE project_monitors SET next_check_at=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND active=1",
                  (_iso(_utc()), monitor_id))
    return _view(monitor_id)


def due(now: datetime | None = None) -> list[dict]:
    return store.rows(
        "SELECT * FROM project_monitors WHERE active=1 AND next_check_at<=? "
        "ORDER BY next_check_at,id LIMIT 20", (_iso(_utc(now)),))


def process_due(now: datetime | None = None) -> int:
    checked = 0
    at = _utc(now)
    for item in due(at):
        if _check(item, at):
            checked += 1
    return checked


def _check(item: dict, now: datetime) -> bool:
    root = workspace.path_for(item["workspace_id"])
    error = None if root.is_dir() else "Workspace directory is unavailable"
    current = _head(root) if error is None else None
    new_commit = bool(current and item["last_commit"] and current != item["last_commit"])
    commit_lines = _commits(root, item["last_commit"], current) if new_commit else []
    completed = store.rows(
        "SELECT e.id,e.task_id,t.goal FROM events e JOIN tasks t ON t.id=e.task_id "
        "WHERE t.workspace_id=? AND t.id<>? AND e.kind='completed' AND e.id>? "
        "AND (t.mode='task' OR t.route NOT IN ('','chat','agent') "
        "OR EXISTS (SELECT 1 FROM deliverables d WHERE d.task_id=t.id)) "
        "ORDER BY e.id LIMIT 10",
        (item["workspace_id"], item["conversation_id"], item["last_event_id"]))
    watermark = completed[-1]["id"] if completed else item["last_event_id"]
    lines = [f"- Git 提交：{text}" for text in commit_lines]
    lines += [f"- AgentFlow 任务完成：{_plain(row['goal'], 100)}（任务 {row['task_id'][:8]}）"
              for row in completed]
    message = (f"### 项目进展 · {item['title']}\n\n"
               + "检测到以下新进展：\n\n" + "\n".join(lines)
               + "\n\n回复这条消息，可以继续分析这些变化。") if lines else None
    next_check = _iso(now + timedelta(minutes=item["interval_minutes"]))
    with store.db() as connection:
        target = connection.execute(
            "SELECT workspace_id FROM tasks WHERE id=?", (item["conversation_id"],)).fetchone()
        if not target or target["workspace_id"] != item["workspace_id"]:
            connection.execute("UPDATE project_monitors SET active=0,last_error=? WHERE id=?",
                               ("Target conversation moved or was deleted", item["id"]))
            return False
        claimed = connection.execute(
            "UPDATE project_monitors SET next_check_at=?,last_checked_at=?,"
            "last_commit=COALESCE(?,last_commit),last_event_id=?,last_error=?,"
            "updated_at=CURRENT_TIMESTAMP WHERE id=? AND active=1 AND next_check_at=?",
            (next_check, _iso(now), current, watermark, error,
             item["id"], item["next_check_at"])).rowcount
        if not claimed:
            return False
        if message:
            message_id = store.new_id()
            connection.execute(
                "INSERT INTO messages(id,task_id,role,body,origin) "
                "VALUES(?,?,'assistant',?,'proactive')",
                (message_id, item["conversation_id"], message))
            connection.execute(
                "INSERT INTO events(task_id,kind,payload) VALUES(?,?,?)",
                (item["conversation_id"], "proactive_update",
                 json.dumps({"monitor_id": item["id"], "message_id": message_id,
                             "git_commit": current if new_commit else None,
                             "completed_tasks": [row["task_id"] for row in completed]})))
            connection.execute("UPDATE project_monitors SET last_message_id=? WHERE id=?",
                               (message_id, item["id"]))
    return True
