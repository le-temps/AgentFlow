"""Background workers return promptly and retain their result in SQLite."""

import tempfile
import threading
import time
import unittest
import json
from pathlib import Path
from unittest.mock import patch

from agentflow import engine

from agentflow.delegation import worker_jobs

from agentflow.persistence import store
from agentflow.runtime.python_harness import AgentRegistry


class WorkerJobsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_db = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "jobs.sqlite3"
        store.init()
        store.run("INSERT INTO tasks(id,goal,status) VALUES('parent','test','running')")

    def tearDown(self):
        store.DB_PATH = self.old_db
        self.temp.cleanup()

    def test_dispatch_is_async_and_result_is_durable(self):
        release = threading.Event()
        agents = AgentRegistry()
        agents.register("test", "A test worker", lambda prompt: (release.wait(5), prompt.upper())[1])
        events = []
        started = time.monotonic()
        job_id = worker_jobs.start("parent", agents, "test", "hello",
                                   lambda kind, **payload: events.append((kind, payload)))
        self.assertLess(time.monotonic() - started, 1)
        self.assertIn(worker_jobs.get("parent", job_id)["status"], {"queued", "running"})
        release.set()
        for _ in range(100):
            if worker_jobs.get("parent", job_id)["status"] == "completed":
                break
            time.sleep(0.02)
        self.assertEqual(worker_jobs.get("parent", job_id)["result"], "HELLO")
        self.assertIn("worker_completed", [kind for kind, _ in events])
        with self.assertRaises(ValueError):
            worker_jobs.get("other-task", job_id)

    def test_worker_completion_wakes_personal_agent_without_fake_user_message(self):
        released = threading.Event()
        turns = []

        def answer(messages, registry, _emit, **_kwargs):
            turns.append(messages)
            if len(turns) == 1:
                registry.execute("start_agent", json.dumps({"agent": "general", "task": "calculate"}))
                return "任务已派发"
            worker_message = next(m for m in messages if m["role"] == "worker")
            self.assertEqual(json.loads(worker_message["body"])["result"], "4")
            released.set()
            return "Worker 计算结果是 4"

        with patch.object(engine.python_harness, "run_turn", side_effect=answer), patch.object(
                engine, "model", return_value="4"):
            task_id = engine.create("帮我算一下", mode="agent")
            self.assertTrue(released.wait(5))
            for _ in range(250):
                with engine._lock:
                    finished = task_id not in engine._running
                if store.task(task_id)["result"] == "Worker 计算结果是 4" and finished:
                    break
                time.sleep(0.02)
            self.assertTrue(finished)
        item = store.task(task_id)
        self.assertEqual(item["result"], "Worker 计算结果是 4")
        self.assertEqual([m["role"] for m in item["messages"]],
                         ["user", "assistant", "worker", "assistant"])
        self.assertEqual(len(turns), 2)

    def test_cancel_marks_running_job_cancelled(self):
        release = threading.Event()
        agents = AgentRegistry()
        agents.register("test", "A test worker", lambda prompt: (release.wait(5), "done")[1])
        events = []
        job_id = worker_jobs.start("parent", agents, "test", "hello",
                                   lambda kind, **payload: events.append((kind, payload)))
        for _ in range(100):
            if worker_jobs.get("parent", job_id)["status"] == "running":
                break
            time.sleep(0.02)
        worker_jobs.cancel("parent", job_id)
        release.set()
        for _ in range(100):
            if worker_jobs.get("parent", job_id)["status"] == "cancelled":
                break
            time.sleep(0.02)
        self.assertEqual(worker_jobs.get("parent", job_id)["status"], "cancelled")
        self.assertIn("worker_cancelled", [kind for kind, _ in events])

    def test_timeout_marks_job_timed_out(self):
        release = threading.Event()
        agents = AgentRegistry()
        agents.register("test", "A test worker", lambda prompt: (release.wait(5), "done")[1])
        finished = []
        job_id = worker_jobs.start("parent", agents, "test", "hello",
                                   lambda kind, **payload: None,
                                   on_finish=lambda job_id: finished.append(job_id),
                                   timeout_seconds=1)
        for _ in range(200):
            if worker_jobs.get("parent", job_id)["status"] in {"completed", "timed_out", "failed"}:
                break
            time.sleep(0.02)
        self.assertEqual(worker_jobs.get("parent", job_id)["status"], "timed_out")
        self.assertEqual(finished, [job_id])
        release.set()
        time.sleep(0.1)
        self.assertEqual(worker_jobs.get("parent", job_id)["status"], "timed_out")
        self.assertEqual(finished, [job_id])

    def test_timeout_is_passed_to_capable_provider(self):
        received = []
        agents = AgentRegistry()
        agents.register("test", "A timed worker",
                        lambda prompt, timeout_seconds=None: received.append(timeout_seconds) or "done")
        job_id = worker_jobs.start("parent", agents, "test", "hello",
                                   lambda kind, **payload: None, timeout_seconds=7)
        for _ in range(100):
            if worker_jobs.get("parent", job_id)["status"] == "completed":
                break
            time.sleep(0.02)
        self.assertEqual(received, [7])


if __name__ == "__main__":
    unittest.main()
