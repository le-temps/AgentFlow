"""Durable background jobs for named Python worker providers."""

import threading
from concurrent.futures import ThreadPoolExecutor

from agentflow.persistence import store


_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agentflow-worker")
DEFAULT_TIMEOUT_SECONDS = 180


def start(task_id: str, agents, name: str, prompt: str, emit, on_finish=None,
          timeout_seconds: int | None = None) -> str:
    timeout_seconds = DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    if not agents.has(name):
        raise ValueError(f"Unknown agent: {name}")
    if timeout_seconds is not None and timeout_seconds < 1:
        raise ValueError("timeout_seconds must be a positive integer or None")
    pending = store.one("SELECT COUNT(*) AS count FROM worker_jobs WHERE task_id=? "
                        "AND status IN ('queued','running')", (task_id,))["count"]
    if pending >= 4:
        raise RuntimeError("At most four background workers may be active for one task")
    job_id = store.new_id()
    store.run("INSERT INTO worker_jobs(id,task_id,agent,prompt,timeout_seconds) VALUES(?,?,?,?,?)",
              (job_id, task_id, name, prompt, timeout_seconds))
    emit("worker_dispatched", worker=name, job_id=job_id, input=prompt, background=True,
         timeout_seconds=timeout_seconds)

    def execute():
        with store.db() as connection:
            changed = connection.execute(
                "UPDATE worker_jobs SET status='running',updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status='queued'", (job_id,)).rowcount
        if not changed:
            return
        def settle_timeout():
            with store.db() as connection:
                changed = connection.execute(
                    "UPDATE worker_jobs SET status='timed_out',error=?,updated_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND status='running'",
                    (f"exceeded {timeout_seconds}s", job_id)).rowcount
            if changed:
                emit("worker_timed_out", worker=name, job_id=job_id,
                     timeout_seconds=timeout_seconds)
                if on_finish is not None:
                    try:
                        on_finish(job_id)
                    except Exception as exc:
                        emit("worker_callback_failed", worker=name, job_id=job_id, error=str(exc))

        timer = threading.Timer(timeout_seconds, settle_timeout)
        timer.daemon = True
        timer.start()
        if _cancelled(job_id):
            _settle_cancelled(job_id, name, emit)
        else:
            try:
                result = agents.invoke(name, prompt, timeout_seconds=timeout_seconds)
                if not isinstance(result, str):
                    raise TypeError("Worker must return text")
            except Exception as exc:
                with store.db() as connection:
                    changed = connection.execute(
                        "UPDATE worker_jobs SET status='failed',error=?,updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=? AND status='running'", (str(exc), job_id)).rowcount
                if changed:
                    emit("worker_failed", worker=name, job_id=job_id, error=str(exc))
            else:
                if _cancelled(job_id):
                    _settle_cancelled(job_id, name, emit)
                else:
                    with store.db() as connection:
                        changed = connection.execute(
                            "UPDATE worker_jobs SET status='completed',result=?,updated_at=CURRENT_TIMESTAMP "
                            "WHERE id=? AND status='running'", (result, job_id)).rowcount
                    if changed:
                        emit("worker_completed", worker=name, job_id=job_id,
                             output=result, background=True)
        timer.cancel()
        try:
            if on_finish is not None and worker_jobs_status(job_id) != "timed_out":
                on_finish(job_id)
        except Exception as exc:
            emit("worker_callback_failed", worker=name, job_id=job_id, error=str(exc))
        finally:
            emit("worker_settled", worker=name, job_id=job_id)

    try:
        _pool.submit(execute)
    except RuntimeError as exc:
        store.run("UPDATE worker_jobs SET status='failed',error=?,updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (str(exc), job_id))
        raise
    return job_id


def worker_jobs_status(job_id: str) -> str:
    row = store.one("SELECT status FROM worker_jobs WHERE id=?", (job_id,))
    return row["status"] if row else "missing"


def _cancelled(job_id: str) -> bool:
    return bool(store.one("SELECT cancel_requested FROM worker_jobs WHERE id=?", (job_id,))
                ["cancel_requested"])


def _settle_cancelled(job_id: str, name: str, emit) -> None:
    with store.db() as connection:
        changed = connection.execute(
            "UPDATE worker_jobs SET status='cancelled',updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status IN ('queued','running')", (job_id,)).rowcount
    if changed:
        emit("worker_cancelled", worker=name, job_id=job_id)


def cancel(task_id: str, job_id: str) -> dict:
    """Request cancellation of a queued or running job (cooperative)."""
    job = store.one("SELECT id,status FROM worker_jobs WHERE task_id=? AND id=?", (task_id, job_id))
    if not job:
        raise ValueError(f"Unknown worker job: {job_id}")
    if job["status"] in {"completed", "failed", "cancelled", "timed_out"}:
        return job
    store.run("UPDATE worker_jobs SET cancel_requested=1,updated_at=CURRENT_TIMESTAMP WHERE id=?",
              (job_id,))
    # A queued job that has not started is settled immediately.
    if job["status"] == "queued":
        store.run("UPDATE worker_jobs SET status='cancelled',updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (job_id,))
    return get(task_id, job_id)


def get(task_id: str, job_id: str) -> dict:
    job = store.one("SELECT id,agent,status,result,error,created_at,updated_at "
                    "FROM worker_jobs WHERE task_id=? AND id=?", (task_id, job_id))
    if not job:
        raise ValueError(f"Unknown worker job: {job_id}")
    return job


def list_for_task(task_id: str) -> list[dict]:
    return store.rows("SELECT id,agent,status,result,error,created_at,updated_at "
                      "FROM worker_jobs WHERE task_id=? ORDER BY created_at,id", (task_id,))
