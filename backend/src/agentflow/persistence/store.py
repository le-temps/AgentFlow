"""SQLite-backed task, document, and event storage."""

import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.getenv("AGENTFLOW_DATA_DIR", "data")) / "agentflow.sqlite3"


def stable_key(name: str, folder_id: str | None, access_level: str = "public") -> str:
    """Identity shared by every version of one document.

    A re-upload creates a fresh ``documents.id`` but keeps this key, so old
    citation links, favourites and eval cases can still be resolved to the
    current version. Folder and clearance are part of the identity because the
    same filename may legitimately exist at different access levels.
    """
    raw = f"{(name or '').strip().lower()}|{folder_id or ''}|{access_level or 'public'}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@contextmanager
def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA temp_store=MEMORY")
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
          content_hash TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          original_ext TEXT, version INTEGER NOT NULL DEFAULT 1,
          updated_at TEXT, superseded INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS sections (
          id TEXT PRIMARY KEY,
          document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
          parent_id TEXT REFERENCES sections(id),
          level INTEGER NOT NULL, title TEXT NOT NULL,
          path TEXT NOT NULL, abstract TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS idx_sections_document ON sections(document_id);
        CREATE INDEX IF NOT EXISTS idx_sections_parent ON sections(parent_id);
        CREATE TABLE IF NOT EXISTS chunks (
          id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
          location TEXT NOT NULL, body TEXT NOT NULL,
          heading TEXT NOT NULL DEFAULT '', start INTEGER NOT NULL DEFAULT 0,
          end INTEGER NOT NULL DEFAULT 0, body_seg TEXT NOT NULL DEFAULT '',
          heading_level INTEGER NOT NULL DEFAULT 0,
          heading_path TEXT NOT NULL DEFAULT '',
          section_id TEXT REFERENCES sections(id));
        CREATE VIRTUAL TABLE IF NOT EXISTS chunk_search USING fts5(body, content='chunks', content_rowid='rowid');
        CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
          INSERT INTO chunk_search(rowid,body) VALUES(new.rowid,new.body); END;
        CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
          INSERT INTO chunk_search(chunk_search,rowid,body) VALUES('delete',old.rowid,old.body); END;
        CREATE VIRTUAL TABLE IF NOT EXISTS chunk_search_zh USING fts5(body_seg, content='chunks', content_rowid='rowid');
        CREATE TRIGGER IF NOT EXISTS chunks_zh_ai AFTER INSERT ON chunks BEGIN
          INSERT INTO chunk_search_zh(rowid,body_seg) VALUES(new.rowid,new.body_seg); END;
        CREATE TRIGGER IF NOT EXISTS chunks_zh_ad AFTER DELETE ON chunks BEGIN
          INSERT INTO chunk_search_zh(chunk_search_zh,rowid,body_seg) VALUES('delete',old.rowid,old.body_seg); END;
        CREATE TABLE IF NOT EXISTS chunk_embeddings (
          chunk_id TEXT PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
          dim INTEGER NOT NULL, vector BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS section_embeddings (
          section_id TEXT PRIMARY KEY REFERENCES sections(id) ON DELETE CASCADE,
          dim INTEGER NOT NULL, vector BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS page_embeddings (
          document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
          page_location TEXT NOT NULL, dim INTEGER NOT NULL, vector BLOB NOT NULL,
          PRIMARY KEY(document_id, page_location));
        CREATE TABLE IF NOT EXISTS experience_edges (
          id TEXT PRIMARY KEY,
          query_embedding BLOB NOT NULL, dim INTEGER NOT NULL,
          from_uri TEXT NOT NULL, to_uri TEXT NOT NULL,
          document_id TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS idx_experience_document ON experience_edges(document_id);
        CREATE INDEX IF NOT EXISTS idx_chunks_document ON chunks(document_id);
        CREATE TABLE IF NOT EXISTS document_imports (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          document_id TEXT, error TEXT, progress TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS tasks (
          id TEXT PRIMARY KEY, goal TEXT NOT NULL, status TEXT NOT NULL, plan TEXT NOT NULL DEFAULT '[]',
          result TEXT NOT NULL DEFAULT '', cursor INTEGER NOT NULL DEFAULT 0,
          cancel_requested INTEGER NOT NULL DEFAULT 0,
          plan_approval_required INTEGER NOT NULL DEFAULT 0,
          plan_approved INTEGER NOT NULL DEFAULT 0,
          access_level TEXT NOT NULL DEFAULT 'public',
          permission_mode TEXT NOT NULL DEFAULT 'ask',
          mode TEXT NOT NULL DEFAULT 'task', route TEXT NOT NULL DEFAULT '',
          model_name TEXT,
          workspace_id TEXT NOT NULL DEFAULT 'agentflow',
          conversation_summary TEXT NOT NULL DEFAULT '',
          conversation_summary_through INTEGER NOT NULL DEFAULT 0,
          todos TEXT NOT NULL DEFAULT '[]',
          turn_step INTEGER NOT NULL DEFAULT 0,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS messages (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          role TEXT NOT NULL, body TEXT NOT NULL, origin TEXT NOT NULL DEFAULT '',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS pending_messages (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          body TEXT NOT NULL, mode TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS worker_jobs (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          agent TEXT NOT NULL, prompt TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
          result TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
          cancel_requested INTEGER NOT NULL DEFAULT 0, timeout_seconds INTEGER,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS approvals (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          tool TEXT NOT NULL, effect TEXT NOT NULL, arguments TEXT NOT NULL,
          decision TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS user_questions (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          questions TEXT NOT NULL, answers TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS goals (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          objective TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
          phase TEXT NOT NULL DEFAULT 'active', rounds_started INTEGER NOT NULL DEFAULT 0,
          max_goal_rounds INTEGER NOT NULL DEFAULT 0, blocked_reason TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS feedback (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          rating TEXT, comment TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS skill_usage (
          task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
          skill_names TEXT NOT NULL DEFAULT '[]',
          outcome TEXT NOT NULL,
          degraded_reason TEXT NOT NULL DEFAULT '',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS skill_reads (
          task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          skill_name TEXT NOT NULL,
          PRIMARY KEY (task_id, skill_name));
        CREATE TABLE IF NOT EXISTS storage (
          key TEXT PRIMARY KEY, value TEXT NOT NULL,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS deliverables (
          id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          path TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS team_tasks (
          id TEXT PRIMARY KEY, subject TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'pending', owner TEXT,
          revision INTEGER NOT NULL DEFAULT 1,
          blocked_by TEXT NOT NULL DEFAULT '[]', write_scopes TEXT NOT NULL DEFAULT '[]',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY, value TEXT NOT NULL,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS credentials (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, value TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS schedules (
          id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL,
          rrule TEXT NOT NULL, target TEXT NOT NULL DEFAULT 'this_session',
          active INTEGER NOT NULL DEFAULT 1,
          next_run_at TEXT, last_run_at TEXT, last_task_id TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS workspaces (
          id TEXT PRIMARY KEY, name TEXT NOT NULL,
          path TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS project_monitors (
          id TEXT PRIMARY KEY,
          workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
          conversation_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          title TEXT NOT NULL, interval_minutes INTEGER NOT NULL,
          active INTEGER NOT NULL DEFAULT 1,
          next_check_at TEXT NOT NULL, last_checked_at TEXT,
          last_commit TEXT, last_event_id INTEGER NOT NULL DEFAULT 0,
          last_message_id TEXT, last_error TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS idx_project_monitors_due
          ON project_monitors(active,next_check_at);
        CREATE TABLE IF NOT EXISTS core_memory (
          task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
          block TEXT NOT NULL, content TEXT NOT NULL,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(task_id, block));
        CREATE TABLE IF NOT EXISTS turn_checkpoints (
          task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
          step INTEGER NOT NULL, history TEXT NOT NULL,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS agent_activity (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          agent TEXT NOT NULL, session_id TEXT, title TEXT, summary TEXT,
          happened_at TEXT, source TEXT, project TEXT, status TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS feishu_chats (
          chat_id TEXT PRIMARY KEY, task_id TEXT NOT NULL,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS chunk_aliases (
          old_document_id TEXT NOT NULL, old_location TEXT NOT NULL,
          new_document_id TEXT NOT NULL, new_location TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(old_document_id, old_location));
        CREATE TABLE IF NOT EXISTS document_elements (
          id TEXT PRIMARY KEY,
          document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
          page INTEGER NOT NULL DEFAULT 0, kind TEXT NOT NULL,
          label TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
          bbox TEXT NOT NULL DEFAULT '[]',
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS idx_document_elements_doc
          ON document_elements(document_id,page);
        """)
        c.execute("INSERT OR IGNORE INTO workspaces(id,name) VALUES('agentflow','AgentFlow')")
        workspace_columns = {row["name"] for row in c.execute("PRAGMA table_info(workspaces)")}
        if "path" not in workspace_columns:
            c.execute("ALTER TABLE workspaces ADD COLUMN path TEXT")
        c.execute("UPDATE workspaces SET path=? WHERE id='agentflow' AND path IS NULL",
                  (str(Path(__file__).resolve().parents[4]),))
        # Hybrid-RAG schema additions: structure fields + jieba-segmented FTS column.
        chunk_columns = {row["name"] for row in c.execute("PRAGMA table_info(chunks)")}
        for name, ddl in (("heading", "TEXT NOT NULL DEFAULT ''"),
                          ("start", "INTEGER NOT NULL DEFAULT 0"),
                          ("end", "INTEGER NOT NULL DEFAULT 0"),
                          ("body_seg", "TEXT NOT NULL DEFAULT ''"),
                          ("heading_level", "INTEGER NOT NULL DEFAULT 0"),
                          ("heading_path", "TEXT NOT NULL DEFAULT ''"),
                          ("section_id", "TEXT"),
                          ("block_type", "TEXT NOT NULL DEFAULT 'text'"),
                          ("element_label", "TEXT NOT NULL DEFAULT ''")):
            if name not in chunk_columns:
                c.execute(f"ALTER TABLE chunks ADD COLUMN {name} {ddl}")
        import_columns = {row["name"] for row in c.execute("PRAGMA table_info(document_imports)")}
        if "progress" not in import_columns:
            c.execute("ALTER TABLE document_imports ADD COLUMN progress TEXT")
        # Existing P0 databases must remain readable after adding the approval fields.
        columns = {row["name"] for row in c.execute("PRAGMA table_info(tasks)")}
        schedule_columns = {row["name"] for row in c.execute("PRAGMA table_info(schedules)")}
        for name in ("next_run_at", "last_run_at", "last_task_id"):
            if name not in schedule_columns:
                c.execute(f"ALTER TABLE schedules ADD COLUMN {name} TEXT")
        for name in ("plan_approval_required", "plan_approved"):
            if name not in columns:
                c.execute(f"ALTER TABLE tasks ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
        if "access_level" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN access_level TEXT NOT NULL DEFAULT 'public'")
        if "permission_mode" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN permission_mode TEXT NOT NULL DEFAULT 'ask'")
        if "mode" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN mode TEXT NOT NULL DEFAULT 'task'")
        if "route" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN route TEXT NOT NULL DEFAULT ''")
        if "model_name" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN model_name TEXT")
        if "conversation_summary" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN conversation_summary TEXT NOT NULL DEFAULT ''")
        if "conversation_summary_through" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN conversation_summary_through INTEGER NOT NULL DEFAULT 0")
        if "todos" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN todos TEXT NOT NULL DEFAULT '[]'")
        if "turn_step" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN turn_step INTEGER NOT NULL DEFAULT 0")
        if "workspace_id" not in columns:
            c.execute("ALTER TABLE tasks ADD COLUMN workspace_id TEXT NOT NULL DEFAULT 'agentflow'")
        message_columns = {row["name"] for row in c.execute("PRAGMA table_info(messages)")}
        if "origin" not in message_columns:
            c.execute("ALTER TABLE messages ADD COLUMN origin TEXT NOT NULL DEFAULT ''")
        pending_columns = {row["name"] for row in c.execute("PRAGMA table_info(pending_messages)")}
        if "role" not in pending_columns:
            c.execute("ALTER TABLE pending_messages ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")
        doc_columns = {row["name"] for row in c.execute("PRAGMA table_info(documents)")}
        if "access_level" not in doc_columns:
            c.execute("ALTER TABLE documents ADD COLUMN access_level TEXT NOT NULL DEFAULT 'public'")
        if "content_hash" not in doc_columns:
            c.execute("ALTER TABLE documents ADD COLUMN content_hash TEXT")
        if "original_ext" not in doc_columns:
            c.execute("ALTER TABLE documents ADD COLUMN original_ext TEXT")
        if "version" not in doc_columns:
            c.execute("ALTER TABLE documents ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
        if "updated_at" not in doc_columns:
            c.execute("ALTER TABLE documents ADD COLUMN updated_at TEXT")
        if "superseded" not in doc_columns:
            c.execute("ALTER TABLE documents ADD COLUMN superseded INTEGER NOT NULL DEFAULT 0")
        for name, ddl in (("stable_key", "TEXT"),
                          ("owner", "TEXT NOT NULL DEFAULT ''"),
                          ("pdf_type", "TEXT"),
                          ("layout_meta", "TEXT NOT NULL DEFAULT '{}'")):
            if name not in doc_columns:
                c.execute(f"ALTER TABLE documents ADD COLUMN {name} {ddl}")
        # Backfill the stable identity for rows created before versioning existed.
        legacy = c.execute("SELECT id,name,folder_id,access_level FROM documents "
                           "WHERE stable_key IS NULL OR stable_key=''").fetchall()
        for row in legacy:
            c.execute("UPDATE documents SET stable_key=? WHERE id=?",
                      (stable_key(row["name"], row["folder_id"], row["access_level"]),
                       row["id"]))
        doc_columns = {row["name"] for row in c.execute("PRAGMA table_info(documents)")}
        job_columns = {row["name"] for row in c.execute("PRAGMA table_info(worker_jobs)")}
        if "cancel_requested" not in job_columns:
            c.execute("ALTER TABLE worker_jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
        if "timeout_seconds" not in job_columns:
            c.execute("ALTER TABLE worker_jobs ADD COLUMN timeout_seconds INTEGER")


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


def create_import(name: str) -> str:
    """Register a background document-import job and return its id."""
    import_id = new_id()
    run("INSERT INTO document_imports(id,name,status) VALUES(?,?,'pending')", (import_id, name))
    return import_id


def set_import_status(import_id: str, status: str, document_id=None, error=None) -> None:
    run("UPDATE document_imports SET status=?,document_id=?,error=? WHERE id=?",
        (status, document_id, error, import_id))


def set_import_progress(import_id: str, progress: str) -> None:
    run("UPDATE document_imports SET progress=? WHERE id=?", (progress, import_id))


def list_imports(limit: int = 50):
    return rows("SELECT * FROM document_imports ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))


def section_descendants(section_id: str):
    """Return all section ids in the subtree rooted at ``section_id`` (inclusive)."""
    return rows("""WITH RECURSIVE sub(id) AS (
        SELECT id FROM sections WHERE id=?
        UNION ALL
        SELECT s.id FROM sections s JOIN sub ON s.parent_id=sub.id
    ) SELECT id FROM sub""", (section_id,))


def sections_of(document_id: str):
    return rows("SELECT * FROM sections WHERE document_id=? ORDER BY level, title", (document_id,))


def event(task_id, kind, payload):
    run("INSERT INTO events(task_id,kind,payload) VALUES(?,?,?)",
        (task_id, kind, json.dumps(payload, ensure_ascii=False)))


def task(task_id):
    item = one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if item:
        item["plan"] = json.loads(item["plan"])
        item["messages"] = rows("SELECT id,role,body,origin,created_at FROM messages WHERE task_id=? ORDER BY rowid", (task_id,))
    return item


def search_messages(task_id, query, limit=10):
    """Search a task's durable conversation: literal substring, then token overlap.

    The literal pass preserves exact-phrase matching (with LIKE escaping); the
    tokenized fallback mirrors DSH session-query's full-text behavior for Chinese
    or paraphrased queries that have no literal match.
    """
    phrase = query.strip()
    if not phrase:
        raise ValueError("Search query must not be empty")
    limit = max(1, min(int(limit), 50))
    escaped = phrase.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    found = rows("SELECT id,role,substr(body,1,600) AS excerpt,created_at FROM messages "
                 "WHERE task_id=? AND body LIKE ? ESCAPE '\\' ORDER BY rowid DESC LIMIT ?",
                 (task_id, f"%{escaped}%", limit))
    if found:
        return found
    terms = re.findall(r"[\w\u4e00-\u9fff]+", phrase.lower())
    chinese = re.findall(r"[\u4e00-\u9fff]", phrase)
    needles = list(dict.fromkeys([term for term in terms if re.search(r"[a-z0-9]", term)] + chinese))[:20]
    if not needles:
        return []
    candidates = rows("SELECT id,role,body,created_at FROM messages WHERE task_id=?", (task_id,))
    scored = []
    for row in candidates:
        lower = (row["body"] or "").lower()
        score = sum(lower.count(needle) for needle in needles)
        if score:
            scored.append((score, row))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    return [{"id": row["id"], "role": row["role"], "excerpt": row["body"][:600],
             "created_at": row["created_at"]} for _, row in scored[:limit]]


def read_message_context(task_id, message_id, before=3, after=3):
    """Read a message and its neighbors by stable message ID."""
    before = max(0, min(int(before), 20))
    after = max(0, min(int(after), 20))
    with db() as c:
        target = c.execute("SELECT rowid FROM messages WHERE task_id=? AND id=?",
                           (task_id, message_id)).fetchone()
        if not target:
            raise ValueError("Message not found in this task")
        previous = c.execute("SELECT id,role,body,created_at FROM messages "
                             "WHERE task_id=? AND rowid<? ORDER BY rowid DESC LIMIT ?",
                             (task_id, target["rowid"], before)).fetchall()
        current = c.execute("SELECT id,role,body,created_at FROM messages WHERE rowid=?",
                            (target["rowid"],)).fetchone()
        following = c.execute("SELECT id,role,body,created_at FROM messages "
                              "WHERE task_id=? AND rowid>? ORDER BY rowid LIMIT ?",
                              (task_id, target["rowid"], after)).fetchall()
    return [dict(row) for row in reversed(previous)] + [dict(current)] + [dict(row) for row in following]


def consume_pending_messages(task_id):
    """Move queued user and worker messages into the next turn atomically."""
    with db() as c:
        pending = c.execute("SELECT id,body,mode,role FROM pending_messages WHERE task_id=? ORDER BY rowid",
                            (task_id,)).fetchall()
        if not pending:
            return 0
        for message in pending:
            c.execute("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,?,?)",
                      (message["id"], task_id, message["role"], message["body"]))
        last_user = next((message for message in reversed(pending) if message["role"] == "user"), None)
        c.execute("UPDATE tasks SET goal=COALESCE(?,goal),mode=?,plan='[]',cursor=0,result='',"
                  "plan_approved=0,cancel_requested=0,status='queued',route='' WHERE id=?",
                  (last_user["body"] if last_user else None,
                   last_user["mode"] if last_user else "agent", task_id))
        c.execute("DELETE FROM pending_messages WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM turn_checkpoints WHERE task_id=?", (task_id,))
        return len(pending)


def pending_messages(task_id):
    """List queued messages not yet handed to the agent (editable/deletable)."""
    return rows("SELECT id,body,mode,role FROM pending_messages WHERE task_id=? ORDER BY rowid", (task_id,))


def update_pending_message(message_id, body):
    run("UPDATE pending_messages SET body=? WHERE id=?", (body, message_id))


def delete_pending_message(message_id):
    run("DELETE FROM pending_messages WHERE id=?", (message_id,))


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


def try_decide_approval(task_id, approval_id, decision):
    """Resolve a pending decision once; duplicate requests cannot restart a turn."""
    if decision not in {"approved", "denied"}:
        raise ValueError("Decision must be 'approved' or 'denied'")
    with db() as connection:
        changed = connection.execute(
            "UPDATE approvals SET decision=? WHERE id=? AND task_id=? AND decision IS NULL",
            (decision, approval_id, task_id)).rowcount
    return changed == 1


def pending_approvals(task_id):
    return rows("SELECT * FROM approvals WHERE task_id=? AND decision IS NULL ORDER BY created_at,id",
                (task_id,))


def request_user_questions(task_id, questions):
    """Store a pending ask-user question set and return its id."""
    question_id = new_id()
    run("INSERT INTO user_questions(id,task_id,questions) VALUES(?,?,?)",
        (question_id, task_id, json.dumps(questions, ensure_ascii=False)))
    return question_id


def submit_user_answers(question_id, answers):
    """Record the user's answers for a pending question set."""
    run("UPDATE user_questions SET answers=? WHERE id=? AND answers IS NULL",
        (json.dumps(answers, ensure_ascii=False), question_id))
    return one("SELECT * FROM user_questions WHERE id=?", (question_id,))


def user_question_answers(question_id):
    """Return the parsed answers for a question set, or None when unanswered."""
    row = one("SELECT answers FROM user_questions WHERE id=?", (question_id,))
    return json.loads(row["answers"]) if row and row["answers"] else None


def record_feedback(task_id, rating=None, comment=None):
    """Store one human feedback entry and return it."""
    feedback_id = new_id()
    run("INSERT INTO feedback(id,task_id,rating,comment) VALUES(?,?,?,?)",
        (feedback_id, task_id, rating, comment))
    return one("SELECT * FROM feedback WHERE id=?", (feedback_id,))


def list_feedback(task_id):
    return rows("SELECT id,rating,comment,created_at FROM feedback WHERE task_id=? "
                "ORDER BY rowid", (task_id,))


def record_skill_read(task_id, skill_name):
    """Record that a task loaded a named skill (deduplicated per task)."""
    run("INSERT OR IGNORE INTO skill_reads(task_id,skill_name) VALUES(?,?)",
        (task_id, skill_name))


def skill_names_read(task_id):
    return [r["skill_name"] for r in rows(
        "SELECT skill_name FROM skill_reads WHERE task_id=? ORDER BY skill_name", (task_id,))]


def record_skill_usage(task_id, outcome, degraded_reason="", skill_names=None):
    """Upsert the per-task experience ledger row (one row per task)."""
    names = skill_names if skill_names is not None else skill_names_read(task_id)
    run("INSERT INTO skill_usage(task_id,skill_names,outcome,degraded_reason,created_at) "
        "VALUES(?,?,?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(task_id) DO UPDATE SET skill_names=excluded.skill_names, "
        "outcome=excluded.outcome, degraded_reason=excluded.degraded_reason",
        (task_id, json.dumps(names, ensure_ascii=False), outcome, degraded_reason or ""))


def list_skill_usage(limit=100):
    return rows("SELECT * FROM skill_usage ORDER BY created_at DESC LIMIT ?", (limit,))


def storage_set(key, value):
    """Upsert one JSON-serializable value in the non-session storage."""
    run("INSERT INTO storage(key,value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
        (key, json.dumps(value, ensure_ascii=False)))
    return {"key": key, "value": value}


def storage_get(key):
    """Return the parsed value under a key, or None when absent."""
    row = one("SELECT value FROM storage WHERE key=?", (key,))
    return json.loads(row["value"]) if row else None


def storage_list():
    return [row["key"] for row in rows("SELECT key FROM storage ORDER BY key")]


def add_deliverable(task_id, path):
    """Record one file as an explicit task deliverable."""
    deliverable_id = new_id()
    run("INSERT INTO deliverables(id,task_id,path) VALUES(?,?,?)",
        (deliverable_id, task_id, path))
    return one("SELECT * FROM deliverables WHERE id=?", (deliverable_id,))


def list_deliverables(task_id):
    return rows("SELECT id,path,created_at FROM deliverables WHERE task_id=? ORDER BY rowid",
                (task_id,))


def setting_get(key):
    """Return the parsed setting value, or None when absent."""
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return json.loads(row["value"]) if row else None


def setting_set(key, value):
    """Upsert one user setting."""
    run("INSERT INTO settings(key,value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP",
        (key, json.dumps(value, ensure_ascii=False)))
    return {"key": key, "value": value}


def setting_list():
    return [{"key": row["key"], "value": json.loads(row["value"])}
            for row in rows("SELECT key,value FROM settings ORDER BY key")]


def credential_set(name, value):
    """Store a named credential (value is a string secret)."""
    credential_id = new_id()
    run("INSERT INTO credentials(id,name,value) VALUES(?,?,?)", (credential_id, name, value))
    return {"id": credential_id, "name": name}


def credential_list():
    return rows("SELECT id,name,created_at,updated_at FROM credentials ORDER BY name")


def credential_get(name):
    """Return the latest credential value for a name, or None when absent."""
    row = one("SELECT value FROM credentials WHERE name=? ORDER BY created_at DESC, id DESC LIMIT 1",
              (name,))
    return row["value"] if row else None


def core_memory_get(task_id):
    """Return the task's core-memory blocks as {block: content}."""
    return {row["block"]: row["content"]
            for row in rows("SELECT block,content FROM core_memory WHERE task_id=? ORDER BY block",
                            (task_id,))}


def core_memory_set(task_id, block, content):
    """Upsert one core-memory block (always-in-context, model-editable)."""
    if not block or not block.strip():
        raise ValueError("block must be a non-empty string")
    run("INSERT INTO core_memory(task_id,block,content,updated_at) "
        "VALUES(?,?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(task_id,block) DO UPDATE SET content=excluded.content, "
        "updated_at=CURRENT_TIMESTAMP", (task_id, block.strip(), content))
    return {"block": block.strip(), "content": content}


def core_memory_delete(task_id, block):
    run("DELETE FROM core_memory WHERE task_id=? AND block=?", (task_id, block))
    return {"deleted": block}


def agent_activity_record(rows_in):
    """Insert extracted agent activities (tuples of 8 fields, see agent_memory)."""
    n = 0
    for r in rows_in:
        run("INSERT INTO agent_activity(agent,session_id,title,summary,happened_at,source,project,status) "
            "VALUES(?,?,?,?,?,?,?,?)", tuple(r))
        n += 1
    return {"recorded": n}


def agent_activity_recent(limit=50, agent=None):
    """Return recent activity rows (newest first), optionally by agent."""
    cap = max(1, min(int(limit), 500))
    cols = "agent,session_id,title,summary,happened_at,source,project,status"
    if agent:
        return rows(f"SELECT {cols} FROM agent_activity WHERE agent=? "
                    "ORDER BY happened_at DESC,id DESC LIMIT ?", (agent, cap))
    return rows(f"SELECT {cols} FROM agent_activity ORDER BY happened_at DESC,id DESC LIMIT ?", (cap,))


def save_turn_checkpoint(task_id, step, history):
    """Persist the turn's step index and model-visible history (snapshot)."""
    run("INSERT INTO turn_checkpoints(task_id,step,history,updated_at) "
        "VALUES(?,?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(task_id) DO UPDATE SET step=excluded.step, history=excluded.history, "
        "updated_at=CURRENT_TIMESTAMP",
        (task_id, step, json.dumps(history, ensure_ascii=False)))
    return {"task_id": task_id, "step": step}


def load_turn_checkpoint(task_id):
    """Return the turn checkpoint (step, history) or None."""
    row = one("SELECT step,history FROM turn_checkpoints WHERE task_id=?", (task_id,))
    return {"step": row["step"], "history": json.loads(row["history"])} if row else None


def clear_turn_checkpoint(task_id):
    run("DELETE FROM turn_checkpoints WHERE task_id=?", (task_id,))


def reconstruct_tool_exchanges(task_id):
    """Fold the events log into the model-visible tool-call/tool-result sequence.

    Mirrors OpenHands EventStream's fold: the append-only event log is the source
    of truth, and this projection derives the tool exchanges the model saw (which
    are not persisted to `messages`). Returns a list of {role, ...} dicts.
    """
    history = []
    for row in rows("SELECT kind,payload FROM events WHERE task_id=? ORDER BY id", (task_id,)):
        if row["kind"] not in ("harness_model_reply", "tool_result"):
            continue
        payload = json.loads(row["payload"])
        if row["kind"] == "harness_model_reply":
            calls = [{"id": call["id"], "type": "function",
                      "function": {"name": call["name"], "arguments": call["arguments"]}}
                     for call in (payload.get("calls") or [])]
            history.append({"role": "assistant", "content": payload.get("text") or None,
                            "tool_calls": calls})
        else:  # tool_result
            if "result" in payload:
                content = json.dumps(payload["result"], ensure_ascii=False)
            else:
                content = json.dumps({"error": payload.get("error")}, ensure_ascii=False)
            history.append({"role": "tool", "tool_call_id": payload.get("call_id"),
                            "content": content})
    return history


def feishu_chat_task(chat_id):
    """Return the AgentFlow task bound to a Feishu chat, or None."""
    row = one("SELECT task_id FROM feishu_chats WHERE chat_id=?", (chat_id,))
    return row["task_id"] if row else None


def feishu_chat_set(chat_id, task_id):
    """Bind a Feishu chat to its AgentFlow task (persists across bot restarts)."""
    run("INSERT INTO feishu_chats(chat_id,task_id) VALUES(?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET task_id=excluded.task_id, "
        "updated_at=CURRENT_TIMESTAMP", (chat_id, task_id))


# ---------------------------------------------------------------- stable citations
def resolve_document_id(doc_id: str) -> str:
    """Map a superseded document id to the current version of the same identity."""
    row = one("SELECT id,stable_key,superseded FROM documents WHERE id=?", (doc_id,))
    if not row or not row["superseded"] or not row["stable_key"]:
        return doc_id
    current = one("SELECT id FROM documents WHERE stable_key=? AND superseded=0 "
                  "ORDER BY version DESC LIMIT 1", (row["stable_key"],))
    return current["id"] if current else doc_id


def record_chunk_aliases(old_document_id: str, new_document_id: str,
                         pairs: list[tuple[str, str]]) -> int:
    """Persist old->new chunk locations so historical citations stay clickable."""
    if not pairs:
        return 0
    with db() as c:
        for old_location, new_location in pairs:
            c.execute("INSERT OR REPLACE INTO chunk_aliases"
                      "(old_document_id,old_location,new_document_id,new_location) "
                      "VALUES(?,?,?,?)",
                      (old_document_id, old_location, new_document_id, new_location))
    return len(pairs)


def resolve_chunk(doc_id: str, location: str) -> tuple[dict | None, dict]:
    """Resolve a possibly-stale ``(document_id, location)`` citation.

    When the citation points at a superseded version, prefer the *current*
    version's chunk so old links open fresh evidence. Falls back to the legacy
    row, then to recorded chunk aliases, then to a page-level fallback. Returns
    the chunk plus a resolution report so callers can show what happened.
    """
    current_id = resolve_document_id(doc_id)
    target = current_id if current_id != doc_id else doc_id
    exact = one("SELECT body,location FROM chunks WHERE document_id=? AND location=?",
                (target, location))
    if exact:
        return exact, {"resolved_by": "current_version" if target != doc_id else "exact",
                       "document_id": target, "from_document_id": doc_id}
    if target != doc_id:
        legacy = one("SELECT body,location FROM chunks WHERE document_id=? AND location=?",
                     (doc_id, location))
        if legacy:
            return legacy, {"resolved_by": "legacy", "document_id": doc_id,
                            "from_document_id": doc_id}
    alias = one("SELECT new_document_id,new_location FROM chunk_aliases "
                "WHERE old_document_id=? AND old_location=?", (doc_id, location))
    if alias:
        aliased = one("SELECT body,location FROM chunks WHERE document_id=? AND location=?",
                      (alias["new_document_id"], alias["new_location"]))
        if aliased:
            return aliased, {"resolved_by": "alias", "document_id": alias["new_document_id"],
                             "from_document_id": doc_id}
    page = re.search(r"page\s*(\d+)", location or "", re.IGNORECASE)
    if page:
        candidate = one("SELECT body,location FROM chunks WHERE document_id=? "
                        "AND location LIKE ? ORDER BY start LIMIT 1",
                        (target, f"%page {page.group(1)}%"))
        if candidate:
            return candidate, {"resolved_by": "page_fallback", "document_id": target,
                               "from_document_id": doc_id}
    return None, {"resolved_by": "unresolved", "document_id": target,
                  "from_document_id": doc_id}


# ---------------------------------------------------------------- layout elements
def write_document_elements(doc_id: str, elements: list[dict]) -> int:
    """Replace a document's structured layout elements (idempotent)."""
    with db() as c:
        c.execute("DELETE FROM document_elements WHERE document_id=?", (doc_id,))
        for element in elements:
            c.execute("INSERT INTO document_elements"
                      "(id,document_id,page,kind,label,body,bbox) VALUES(?,?,?,?,?,?,?)",
                      (new_id(), doc_id, int(element.get("page") or 0),
                       str(element.get("kind") or "unknown"),
                       str(element.get("label") or ""), str(element.get("body") or ""),
                       json.dumps(element.get("bbox") or [], ensure_ascii=False)))
    return len(elements)


def list_document_elements(doc_id: str, kinds: list[str] | None = None) -> list[dict]:
    """Return a document's layout elements, optionally filtered by kind."""
    sql = ("SELECT page,kind,label,body,bbox FROM document_elements "
           "WHERE document_id=?")
    params: list = [doc_id]
    if kinds:
        sql += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
        params.extend(kinds)
    sql += " ORDER BY page,rowid"
    return rows(sql, tuple(params))
