"""Shared team task board, ported from DSH `agent-team` (reduced).

A same-workspace shared task board with compare-and-set mutation. The teammate
roster, inbox messaging, and write-scope conflict warnings from DSH are omitted;
`owner` is a plain string (agent name) rather than a Session id.
"""

import json

from agentflow.persistence import store

STATUSES = ("pending", "in_progress", "completed", "deleted")
ACTIONS = ("claim", "release", "edit", "set_dependencies", "complete",
           "reopen", "reassign", "delete")


def _decode(row: dict) -> dict:
    return {"id": row["id"], "revision": row["revision"], "subject": row["subject"],
            "description": row["description"], "status": row["status"], "owner": row["owner"],
            "blocked_by": json.loads(row["blocked_by"]),
            "write_scopes": json.loads(row["write_scopes"])}


def _view(task_id: str) -> dict:
    row = store.one("SELECT * FROM team_tasks WHERE id=?", (task_id,))
    if row is None:
        raise ValueError(f"Unknown team task: {task_id}")
    return _decode(row)


def create(subject: str, description: str = "", blocked_by=None, write_scopes=None) -> dict:
    if not subject or not subject.strip():
        raise ValueError("subject must be a non-empty string")
    task_id = store.new_id()
    store.run("INSERT INTO team_tasks(id,subject,description,blocked_by,write_scopes) VALUES(?,?,?,?,?)",
              (task_id, subject.strip(), description, json.dumps(blocked_by or []),
               json.dumps(write_scopes or [])))
    return _view(task_id)


def list_tasks(status=None, owner=None, unowned=False, cursor=0, limit=50):
    clauses = ["status != 'deleted'"]
    params = []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if owner:
        clauses.append("owner = ?")
        params.append(owner)
    if unowned:
        clauses.append("owner IS NULL")
    query = ("SELECT * FROM team_tasks WHERE " + " AND ".join(clauses)
             + " ORDER BY created_at,id LIMIT ? OFFSET ?")
    params.extend([max(1, min(int(limit), 100)), max(0, int(cursor))])
    return [_decode(row) for row in store.rows(query, tuple(params))]


def get(task_id: str) -> dict:
    return _view(task_id)


def update(task_id: str, expected_revision: int, action: str, subject=None,
           description=None, blocked_by=None, write_scopes=None, owner=None) -> dict:
    if action not in ACTIONS:
        raise ValueError(f"Unknown team task action: {action}")
    if not isinstance(expected_revision, int) or expected_revision < 1:
        raise ValueError("expected_revision must be a positive integer")
    row = store.one("SELECT id FROM team_tasks WHERE id=? AND revision=?",
                    (task_id, expected_revision))
    if row is None:
        raise ValueError("Team task not found or revision mismatch")
    next_revision = expected_revision + 1
    if action == "claim":
        store.run("UPDATE team_tasks SET revision=?, status='in_progress', owner=?, "
                  "updated_at=CURRENT_TIMESTAMP WHERE id=?", (next_revision, owner or "", task_id))
    elif action == "release":
        store.run("UPDATE team_tasks SET revision=?, status='pending', owner=NULL, "
                  "updated_at=CURRENT_TIMESTAMP WHERE id=?", (next_revision, task_id))
    elif action == "edit":
        if subject is None and description is None:
            raise ValueError("edit requires subject or description")
        store.run("UPDATE team_tasks SET revision=?, subject=COALESCE(?,subject), "
                  "description=COALESCE(?,description), updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (next_revision, subject, description, task_id))
    elif action == "set_dependencies":
        store.run("UPDATE team_tasks SET revision=?, blocked_by=?, updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (next_revision, json.dumps(blocked_by or []), task_id))
    elif action == "complete":
        store.run("UPDATE team_tasks SET revision=?, status='completed', updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (next_revision, task_id))
    elif action == "reopen":
        store.run("UPDATE team_tasks SET revision=?, status='pending', updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (next_revision, task_id))
    elif action == "reassign":
        store.run("UPDATE team_tasks SET revision=?, owner=?, updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (next_revision, owner or "", task_id))
    elif action == "delete":
        store.run("UPDATE team_tasks SET revision=?, status='deleted', updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (next_revision, task_id))
    return _view(task_id)
