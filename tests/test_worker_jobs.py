"""Background workers return promptly and retain their result in SQLite."""

import tempfile
import threading
import time
import unittest
from pathlib import Path

from agentflow import store, worker_jobs
from agentflow.python_harness import AgentRegistry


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


if __name__ == "__main__":
    unittest.main()
