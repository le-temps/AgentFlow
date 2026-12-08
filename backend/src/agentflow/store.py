"""SQLite-backed task, document, and event storage."""

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.getenv("AGENTFLOW_DATA_DIR", "data")) / "agentflow.sqlite3"


@contextmanager
def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=WAL")
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def init():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS folders (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, parent_id TEXT REFERENCES folders(id),
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS documents (
          id TEXT PRIMARY KEY, folder_id TEXT REFERENCES folders(id), name TEXT NOT NULL,
          body TEXT NOT NULL, access_level TEXT NOT NULL DEFAULT 'public',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS chunks (
          id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
          location TEXT NOT NULL, body TEXT NOT NULL);
        CREATE VIRTUAL TABLE IF NOT EXISTS chunk_search USING fts5(body, content='chunks', content_rowid='rowid');
        CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
          INSERT INTO chunk_search(rowid,body) VALUES(new.rowid,new.body); END;
        CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
          INSERT INTO chunk_search(chunk_search,rowid,body) VALUES('delete',old.rowid,old.body); END;
        CREATE TABLE IF NOT EXISTS tasks (
          id TEXT PRIMARY KEY, goal TEXT NOT NULL, status TEXT NOT NULL, plan TEXT NOT NULL DEFAULT '[]',
          result TEXT NOT NULL DEFAULT '', cursor INTEGER NOT NULL DEFAULT 0,
          cancel_requested INTEGER NOT NULL DEFAULT 0,
          plan_approval_required INTEGER NOT NULL DEFAULT 0,
          plan_approved INTEGER NOT NULL DEFAULT 0,
          access_level TEXT NOT NULL DEFAULT 'public',
          mode TEXT NOT NULL DEFAULT 'task', route TEXT NOT NULL DEFAULT '',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS messages (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          role TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS pending_messages (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          body TEXT NOT NULL, mode TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS worker_jobs (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          agent TEXT NOT NULL, prompt TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
          result TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS approvals (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          tool TEXT NOT NULL, effect TEXT NOT NULL, arguments TEXT NOT NULL,
          decision TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        # Existing P0 databases must remain readable after adding the approval fields.
        columns = {row["name"] for row in c.execute("PRAGMA table_info(tasks)")}
        for name in ("plan_approval_required", "plan_approved"):
            if name not in columns:
                c.execute(f"ALTER TABLE tasks ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
        if "access_level" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN access_level TEXT NOT NULL DEFAULT 'public'")
        if "mode" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN mode TEXT NOT NULL DEFAULT 'task'")
        if "route" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN route TEXT NOT NULL DEFAULT ''")
        doc_columns = {row["name"] for row in c.execute("PRAGMA table_info(documents)")}
        if "access_level" not in doc_columns:
            c.execute("ALTER TABLE documents ADD COLUMN access_level TEXT NOT NULL DEFAULT 'public'")


def new_id():
    return uuid.uuid4().hex


def rows(query, params=()):
    with db() as c:
        return [dict(r) for r in c.execute(query, params).fetchall()]


def one(query, params=()):
    result = rows(query, params)
    return result[0] if result else None


def run(query, params=()):
    with db() as c:
        c.execute(query, params)


def event(task_id, kind, payload):
    run("INSERT INTO events(task_id,kind,payload) VALUES(?,?,?)",
        (task_id, kind, json.dumps(payload, ensure_ascii=False)))


def task(task_id):
    item = one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if item:
        item["plan"] = json.loads(item["plan"])
        item["messages"] = rows("SELECT role,body,created_at FROM messages WHERE task_id=? ORDER BY rowid", (task_id,))
    return item


def consume_pending_messages(task_id):
    """Move queued user messages into the next turn as one atomic batch."""
    with db() as c:
        pending = c.execute("SELECT id,body,mode FROM pending_messages WHERE task_id=? ORDER BY rowid",
                            (task_id,)).fetchall()
        if not pending:
            return 0
        for message in pending:
            c.execute("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
                      (message["id"], task_id, message["body"]))
        last = pending[-1]
        c.execute("UPDATE tasks SET goal=?,mode=?,plan='[]',cursor=0,result='',"
                  "plan_approved=0,cancel_requested=0,status='queued',route='' WHERE id=?",
                  (last["body"], last["mode"], task_id))
        c.execute("DELETE FROM pending_messages WHERE task_id=?", (task_id,))
        return len(pending)


def request_approval(task_id, tool, effect, arguments):
    """Create a pending tool-approval request and return its id."""
    approval_id = new_id()
    run("INSERT INTO approvals(id,task_id,tool,effect,arguments) VALUES(?,?,?,?,?)",
        (approval_id, task_id, tool, effect, arguments))
    return approval_id


def decide_approval(approval_id, decision):
    if decision not in {"approved", "denied"}:
        raise ValueError("Decision must be 'approved' or 'denied'")
    run("UPDATE approvals SET decision=? WHERE id=? AND decision IS NULL", (decision, approval_id))
    return one("SELECT * FROM approvals WHERE id=?", (approval_id,))


def pending_approvals(task_id):
    return rows("SELECT * FROM approvals WHERE task_id=? AND decision IS NULL ORDER BY created_at,id",
                (task_id,))
