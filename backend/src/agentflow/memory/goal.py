"""Same-session goal domain, ported from DSH `goal` (reduced).

Persistence + lifecycle (create / get / compare-and-set update) for one
long-running objective per task. The automatic continuation-round driver and the
authority checks (direct-human-request, blocked threshold, resume-paused) from
DSH are intentionally omitted — AgentFlow's loop is user-initiated per turn, and
those checks depend on DSH's round machinery.
"""

from agentflow.persistence import store

PHASES = ("active", "paused", "blocked", "complete")


def _view(goal_id: str) -> dict:
    row = store.one("SELECT id,revision,objective,phase,rounds_started,max_goal_rounds,blocked_reason "
                    "FROM goals WHERE id=?", (goal_id,))
    if row is None:
        raise ValueError(f"Unknown goal: {goal_id}")
    return {"id": row["id"], "revision": row["revision"], "objective": row["objective"],
            "phase": row["phase"], "rounds_started": row["rounds_started"],
            "max_goal_rounds": row["max_goal_rounds"], "blocked_reason": row["blocked_reason"]}


def create(task_id: str, objective: str, max_goal_rounds: int | None = None) -> dict:
    if not objective or not objective.strip():
        raise ValueError("objective must be a non-empty string")
    goal_id = store.new_id()
    store.run("INSERT INTO goals(id,task_id,objective,max_goal_rounds) VALUES(?,?,?,?)",
              (goal_id, task_id, objective.strip(), max_goal_rounds or 0))
    return _view(goal_id)


def get(task_id: str) -> dict | None:
    """Return the task's latest goal, or None when no goal exists."""
    row = store.one("SELECT id FROM goals WHERE task_id=? ORDER BY created_at DESC, id DESC LIMIT 1",
                    (task_id,))
    return _view(row["id"]) if row else None


def update(task_id: str, goal_id: str, revision: int, action: str,
           objective: str | None = None, max_goal_rounds: int | None = None,
           blocked_reason: str | None = None) -> dict:
    """Compare-and-set update: the goal id + revision must match the stored row."""
    if action not in ("edit", "pause", "resume", "complete", "blocked"):
        raise ValueError(f"Unknown goal action: {action}")
    if not isinstance(revision, int) or revision < 1:
        raise ValueError("revision must be a positive integer")
    row = store.one("SELECT id FROM goals WHERE id=? AND task_id=? AND revision=?",
                    (goal_id, task_id, revision))
    if row is None:
        raise ValueError("Goal not found or revision mismatch")
    next_revision = revision + 1
    if action == "edit":
        if objective is None and max_goal_rounds is None:
            raise ValueError("edit requires objective or max_goal_rounds")
        store.run("UPDATE goals SET revision=?, objective=COALESCE(?,objective), "
                  "max_goal_rounds=COALESCE(?,max_goal_rounds), updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (next_revision, objective, max_goal_rounds, goal_id))
    elif action == "pause":
        store.run("UPDATE goals SET revision=?, phase='paused', updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (next_revision, goal_id))
    elif action == "resume":
        store.run("UPDATE goals SET revision=?, phase='active', updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (next_revision, goal_id))
    elif action == "complete":
        store.run("UPDATE goals SET revision=?, phase='complete', updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (next_revision, goal_id))
    else:  # blocked
        if not blocked_reason or not blocked_reason.strip():
            raise ValueError("blocked_reason is required with action blocked")
        store.run("UPDATE goals SET revision=?, phase='blocked', blocked_reason=?, "
                  "updated_at=CURRENT_TIMESTAMP WHERE id=?", (next_revision, blocked_reason.strip(), goal_id))
    return _view(goal_id)
