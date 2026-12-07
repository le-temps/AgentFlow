"""P0 behavior: durable files, retrieval cleanup, and an agent task run."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine, knowledge, store


class P0Test(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "agentflow.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.original
        self.temp.cleanup()

    def test_document_delete_removes_search_index_and_data_survives_reopen(self):
        doc_id = knowledge.add_document(None, "notes.txt", "项目计划包含月度审查和预算表。".encode())
        self.assertTrue(knowledge.search("预算"))
        store.init()  # simulate another process opening persisted data
        self.assertEqual(store.one("SELECT name FROM documents WHERE id=?", (doc_id,))["name"], "notes.txt")
        store.run("DELETE FROM documents WHERE id=?", (doc_id,))
        self.assertFalse(knowledge.search("预算"))

    def test_planner_researcher_writer_reviewer_and_trace(self):
        knowledge.add_document(None, "evidence.txt", "预算为一万元。".encode())
        answers = iter([json.dumps(["查找预算"]), "预算是一万元 [evidence.txt, text, char 1]",
                        json.dumps({"approved": True, "reason": "有依据", "revision": "", "follow_up_query": ""})])
        with patch.object(engine, "model", side_effect=lambda _prompt, **_kwargs: next(answers)):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("预算是多少？")
        task = store.task(task_id)
        self.assertEqual(task["status"], "completed")
        self.assertIn("一万元", task["result"])
        events = store.rows("SELECT kind,payload FROM events WHERE task_id=? ORDER BY id", (task_id,))
        self.assertIn("plan", [e["kind"] for e in events])
        self.assertIn("completed", [e["kind"] for e in events])
        agents = [json.loads(e["payload"]).get("agent") for e in events]
        self.assertTrue({"planner", "researcher", "writer", "reviewer"}.issubset(agents))

    def test_resume_from_saved_step_keeps_evidence(self):
        knowledge.add_document(None, "facts.txt", b"Budget: 100 yuan")
        task_id = store.new_id()
        plan = ["Find Budget"]
        store.run("INSERT INTO tasks(id,goal,status,plan,cursor) VALUES(?,?,'paused',?,1)",
                  (task_id, "What is the budget?", json.dumps(plan)))
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
                  (store.new_id(), task_id, "What is the budget?"))
        prompts = []

        def fake_model(prompt, **_kwargs):
            prompts.append(prompt)
            if "Review" in prompt:
                return json.dumps({"approved": True, "reason": "source present", "revision": "",
                                   "follow_up_query": ""})
            return "100 yuan [facts.txt, text, char 1]"

        with patch.object(engine, "model", side_effect=fake_model):
            with patch.object(engine, "launch", side_effect=engine._work):
                engine.resume(task_id)
        self.assertEqual(store.task(task_id)["status"], "completed")
        self.assertTrue(any("Budget: 100 yuan" in prompt for prompt in prompts))


if __name__ == "__main__":
    unittest.main()
