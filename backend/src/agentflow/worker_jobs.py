"""Durable background jobs for named Python worker providers."""

import time
from concurrent.futures import ThreadPoolExecutor

from agentflow import store


_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agentflow-worker")


def start(task_id: str, agents, name: str, prompt: str, emit, on_finish=None,
          timeout_seconds: int | None = None) -> str:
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
        store.run("UPDATE worker_jobs SET status='running',updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (job_id,))
        started = time.time()
        if _cancelled(job_id):
            _settle_cancelled(job_id, name, emit)
        else:
            try:
                result = agents.invoke(name, prompt)
                if not isinstance(result, str):
                    raise TypeError("Worker must return text")
            except Exception as exc:
                emit("worker_failed", worker=name, job_id=job_id, error=str(exc))
                store.run("UPDATE worker_jobs SET status='failed',error=?,updated_at=CURRENT_TIMESTAMP "
                          "WHERE id=?", (str(exc), job_id))
            else:
                if _cancelled(job_id):
                    _settle_cancelled(job_id, name, emit)
                elif timeout_seconds is not None and time.time() - started > timeout_seconds:
                    emit("worker_timed_out", worker=name, job_id=job_id, timeout_seconds=timeout_seconds)
                    store.run("UPDATE worker_jobs SET status='timed_out',error=?,updated_at=CURRENT_TIMESTAMP "
                              "WHERE id=?", (f"exceeded {timeout_seconds}s", job_id))
                else:
                    emit("worker_completed", worker=name, job_id=job_id, output=result, background=True)
                    store.run("UPDATE worker_jobs SET status='completed',result=?,updated_at=CURRENT_TIMESTAMP "
                              "WHERE id=?", (result, job_id))
        try:
            if on_finish is not None:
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


def _cancelled(job_id: str) -> bool:
    return bool(store.one("SELECT cancel_requested FROM worker_jobs WHERE id=?", (job_id,))
                ["cancel_requested"])


def _settle_cancelled(job_id: str, name: str, emit) -> None:
    emit("worker_cancelled", worker=name, job_id=job_id)
    store.run("UPDATE worker_jobs SET status='cancelled',updated_at=CURRENT_TIMESTAMP WHERE id=?",
              (job_id,))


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
