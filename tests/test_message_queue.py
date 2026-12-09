"""A busy personal agent accepts and persists follow-up messages."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine

from agentflow.persistence import store


class MessageQueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_db = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "messages.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.old_db
        self.temp.cleanup()

    def test_follow_ups_are_batched_after_current_turn(self):
        entered = threading.Event()
        release = threading.Event()
        seen = []

        def answer(messages, _registry, _emit, **_kwargs):
            seen.append([message["body"] for message in messages])
            if len(seen) == 1:
                entered.set()
                self.assertTrue(release.wait(5))
            return f"answer {len(seen)}"

        with patch.object(engine.python_harness, "run_turn", side_effect=answer):
            task_id = engine.create("first", mode="agent")
            self.assertTrue(entered.wait(5))
            first = engine.receive_message(task_id, "second", "agent")
            third = engine.receive_message(task_id, "third", "agent")
            self.assertTrue(first["queued"])
            self.assertTrue(third["queued"])
            self.assertEqual(len(store.rows("SELECT id FROM pending_messages WHERE task_id=?",
                                            (task_id,))), 2)
            release.set()
            for _ in range(250):
                with engine._lock:
                    finished = task_id not in engine._running
                if store.task(task_id)["result"] == "answer 2" and finished:
                    break
                time.sleep(0.02)
        self.assertEqual(store.task(task_id)["result"], "answer 2")
        self.assertEqual(seen[1], ["first", "answer 1", "second", "third"])
        self.assertEqual(store.rows("SELECT * FROM pending_messages WHERE task_id=?",
                                    (task_id,)), [])


if __name__ == "__main__":
    unittest.main()
