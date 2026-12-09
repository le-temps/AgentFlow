"""Scheduled follow-ups, ported from DSH `schedule` package (reduced).

Persists scheduled follow-ups (title, prompt, RFC 5545 rrule, target). The
actual delivery loop that fires each occurrence is not ported — AgentFlow is a
user-initiated desktop app, not a long-running scheduler daemon; the stored
rules are the durable contract a future scheduler can consume.
"""

from datetime import datetime, timedelta, timezone

from agentflow.persistence import store


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("run_at must include a time zone")
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _next_time(previous: datetime, rule: str, now: datetime) -> datetime | None:
    if rule == "once":
        return None
    interval = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}.get(rule)
    if interval is None:
        raise ValueError("repeat must be once, daily, or weekly")
    candidate = previous + interval
    while candidate <= now:
        candidate += interval
    return candidate


def create_desktop(title: str, prompt: str, run_at: str, repeat: str = "once") -> dict:
    when = _utc(run_at)
    if when <= datetime.now(timezone.utc):
        raise ValueError("run_at must be in the future")
    _next_time(when, repeat, when)
    if not title.strip() or not prompt.strip():
        raise ValueError("title and prompt are required")
    schedule_id = store.new_id()
    store.run("INSERT INTO schedules(id,title,prompt,rrule,target,next_run_at) "
              "VALUES(?,?,?,?,?,?)", (schedule_id, title.strip(), prompt.strip(),
              repeat, "new", _iso(when)))
    return _view(schedule_id)


def due(now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    return store.rows("SELECT id,title,prompt,rrule,next_run_at FROM schedules "
                      "WHERE active=1 AND next_run_at IS NOT NULL AND next_run_at<=? "
                      "ORDER BY next_run_at LIMIT 20", (_iso(now),))


def claim(schedule_id: str, expected_run: str, task_id: str, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    row = store.one("SELECT rrule FROM schedules WHERE id=? AND active=1 AND next_run_at=?",
                    (schedule_id, expected_run))
    if not row:
        return False
    next_run = _next_time(_utc(expected_run), row["rrule"], now)
    store.run("UPDATE schedules SET next_run_at=?,last_run_at=?,last_task_id=?, "
              "active=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND next_run_at=?",
              (_iso(next_run) if next_run else None, _iso(now), task_id,
               1 if next_run else 0, schedule_id, expected_run))
    return True

TARGETS = ("this_session", "new_once", "new")


def _view(schedule_id: str) -> dict:
    row = store.one("SELECT id,title,prompt,rrule,target,active,next_run_at,last_run_at,last_task_id,created_at,updated_at "
                    "FROM schedules WHERE id=?", (schedule_id,))
    if row is None:
        raise ValueError(f"Unknown schedule: {schedule_id}")
    row["active"] = bool(row["active"])
    return row


def create(title: str, prompt: str, rrule: str, target: str = "this_session") -> dict:
    if not title or not title.strip():
        raise ValueError("title must be a non-empty string")
    if not prompt or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")
    if not rrule or not rrule.strip():
        raise ValueError("rrule must be a non-empty string")
    if target not in TARGETS:
        raise ValueError(f"Unknown target: {target}")
    schedule_id = store.new_id()
    store.run("INSERT INTO schedules(id,title,prompt,rrule,target) VALUES(?,?,?,?,?)",
              (schedule_id, title.strip(), prompt.strip(), rrule.strip(), target))
    return _view(schedule_id)


def list_schedules(active=None, limit=100, offset=0):
    clauses = []
    params = []
    if active is not None:
        clauses.append("active = ?")
        params.append(1 if active else 0)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.extend([max(1, min(int(limit), 500)), max(0, int(offset))])
    return [_view(row["id"]) for row in store.rows(
        f"SELECT id FROM schedules{where} ORDER BY created_at,id LIMIT ? OFFSET ?", tuple(params))]


def view(schedule_id: str) -> dict:
    return _view(schedule_id)


def edit(schedule_id: str, action: str, title=None, prompt=None, rrule=None, target=None,
         active=None) -> dict:
    if action not in ("update", "pause", "resume", "delete"):
        raise ValueError(f"Unknown schedule action: {action}")
    _view(schedule_id)  # ensure exists
    if action == "pause":
        store.run("UPDATE schedules SET active=0, updated_at=CURRENT_TIMESTAMP WHERE id=?", (schedule_id,))
    elif action == "resume":
        store.run("UPDATE schedules SET active=1, updated_at=CURRENT_TIMESTAMP WHERE id=?", (schedule_id,))
    elif action == "delete":
        store.run("DELETE FROM schedules WHERE id=?", (schedule_id,))
        return {"id": schedule_id, "deleted": True}
    else:  # update
        if not any(value is not None for value in (title, prompt, rrule, target, active)):
            raise ValueError("update requires at least one field")
        if target is not None and target not in TARGETS:
            raise ValueError(f"Unknown target: {target}")
        store.run("UPDATE schedules SET title=COALESCE(?,title), prompt=COALESCE(?,prompt), "
                  "rrule=COALESCE(?,rrule), target=COALESCE(?,target), "
                  "active=COALESCE(?,active), updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (title, prompt, rrule, target, active, schedule_id))
    return _view(schedule_id)
