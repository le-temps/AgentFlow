"""Durable background jobs for named Python worker providers."""

from concurrent.futures import ThreadPoolExecutor

from agentflow import store


_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agentflow-worker")


def start(task_id: str, agents, name: str, prompt: str, emit) -> str:
    if not agents.has(name):
        raise ValueError(f"Unknown agent: {name}")
    pending = store.one("SELECT COUNT(*) AS count FROM worker_jobs WHERE task_id=? "
                        "AND status IN ('queued','running')", (task_id,))["count"]
    if pending >= 4:
        raise RuntimeError("At most four background workers may be active for one task")
    job_id = store.new_id()
    store.run("INSERT INTO worker_jobs(id,task_id,agent,prompt) VALUES(?,?,?,?)",
              (job_id, task_id, name, prompt))
    emit("worker_dispatched", worker=name, job_id=job_id, input=prompt, background=True)

    def execute():
        store.run("UPDATE worker_jobs SET status='running',updated_at=CURRENT_TIMESTAMP WHERE id=?",
                  (job_id,))
        try:
            result = agents.invoke(name, prompt)
            if not isinstance(result, str):
                raise TypeError("Worker must return text")
        except Exception as exc:
            emit("worker_failed", worker=name, job_id=job_id, error=str(exc))
            store.run("UPDATE worker_jobs SET status='failed',error=?,updated_at=CURRENT_TIMESTAMP "
                      "WHERE id=?", (str(exc), job_id))
        else:
            emit("worker_completed", worker=name, job_id=job_id, output=result, background=True)
            store.run("UPDATE worker_jobs SET status='completed',result=?,updated_at=CURRENT_TIMESTAMP "
                      "WHERE id=?", (result, job_id))

    try:
        _pool.submit(execute)
    except RuntimeError as exc:
        store.run("UPDATE worker_jobs SET status='failed',error=?,updated_at=CURRENT_TIMESTAMP "
                  "WHERE id=?", (str(exc), job_id))
        raise
    return job_id


def get(task_id: str, job_id: str) -> dict:
    job = store.one("SELECT id,agent,status,result,error,created_at,updated_at "
                    "FROM worker_jobs WHERE task_id=? AND id=?", (task_id, job_id))
    if not job:
        raise ValueError(f"Unknown worker job: {job_id}")
    return job


def list_for_task(task_id: str) -> list[dict]:
    return store.rows("SELECT id,agent,status,result,error,created_at,updated_at "
                      "FROM worker_jobs WHERE task_id=? ORDER BY created_at,id", (task_id,))
