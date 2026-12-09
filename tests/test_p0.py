"""P0 behavior: durable files, retrieval cleanup, and an agent task run."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine

from agentflow.persistence import store

from agentflow.retrieval import knowledge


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

    def test_plan_requires_explicit_approval_and_accepts_user_edit(self):
        knowledge.add_document(None, "facts.txt", b"Budget: 100 yuan")
        answers = iter([json.dumps(["Find budget"]), "Budget is 100 yuan [facts.txt, text, char 1]",
                        json.dumps({"approved": True, "reason": "supported", "revision": "",
                                    "follow_up_query": ""})])
        with patch.object(engine, "model", side_effect=lambda _prompt, **_kwargs: next(answers)):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the budget?", require_plan_approval=True)
                self.assertEqual(store.task(task_id)["status"], "waiting_approval")
                self.assertEqual(store.task(task_id)["cursor"], 0)
                engine.approve_plan(task_id, ["Find budget in facts.txt"])
        self.assertEqual(store.task(task_id)["status"], "completed")
        kinds = [e["kind"] for e in store.rows("SELECT kind FROM events WHERE task_id=?", (task_id,))]
        self.assertIn("approval_required", kinds)
        self.assertIn("plan_approved", kinds)

    def test_model_failure_degrades_to_cited_source_excerpts(self):
        knowledge.add_document(None, "facts.txt", b"PROJECT BUDGET 100 YUAN")
        with patch.object(engine, "model", side_effect=RuntimeError("model offline")):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the PROJECT BUDGET?")
        item = store.task(task_id)
        self.assertEqual(item["status"], "completed")
        self.assertIn("[facts.txt, text, char 1]", item["result"])
        self.assertGreaterEqual(len(store.rows("SELECT * FROM events WHERE task_id=? AND kind='degraded'",
                                                (task_id,))), 2)

    def test_reviewer_rejection_does_not_publish_unsupported_draft(self):
        knowledge.add_document(None, "facts.txt", b"PROJECT BUDGET 100 YUAN")
        answers = iter([json.dumps(["PROJECT BUDGET"]), "The budget is 999 yuan.",
                        json.dumps({"approved": False, "reason": "unsupported", "revision": "",
                                    "follow_up_query": "missing-source"})])
        with patch.object(engine, "model", side_effect=lambda _prompt, **_kwargs: next(answers)):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the PROJECT BUDGET?")
        item = store.task(task_id)
        self.assertEqual(item["status"], "completed")
        self.assertNotIn("999", item["result"])
        self.assertIn("[facts.txt, text, char 1]", item["result"])

    def test_hallucinated_citation_is_replaced_with_real_evidence(self):
        knowledge.add_document(None, "facts.txt", b"PROJECT BUDGET 100 YUAN")
        answers = iter([json.dumps(["PROJECT BUDGET"]),
                        "Budget is 999 yuan [invented.txt, page 1]",
                        json.dumps({"approved": True, "reason": "ok", "revision": "",
                                    "follow_up_query": ""})])
        with patch.object(engine, "model", side_effect=lambda _prompt, **_kwargs: next(answers)):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the PROJECT BUDGET?")
        item = store.task(task_id)
        self.assertNotIn("999", item["result"])
        self.assertIn("[facts.txt, text, char 1]", item["result"])
        self.assertTrue(store.rows("SELECT id FROM events WHERE task_id=? AND kind='citation_rejected'",
                                   (task_id,)))

    def test_citation_may_omit_location_segment_prefix(self):
        # Regression: models often cite just "char N" for a "text, char N" hit.
        # The citation gate must accept this instead of degrading to raw excerpts.
        knowledge.add_document(None, "facts.txt", b"PROJECT BUDGET 100 YUAN")
        answers = iter([json.dumps(["PROJECT BUDGET"]),
                        "Budget is 100 yuan [facts.txt, char 1]",
                        json.dumps({"approved": True, "reason": "ok", "revision": "",
                                    "follow_up_query": ""})])
        with patch.object(engine, "model", side_effect=lambda _prompt, **_kwargs: next(answers)):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the PROJECT BUDGET?")
        item = store.task(task_id)
        self.assertEqual(item["status"], "completed")
        self.assertIn("100 yuan", item["result"])
        self.assertNotIn("尚未形成可靠结论", item["result"])
        self.assertFalse(store.rows(
            "SELECT id FROM events WHERE task_id=? AND kind='citation_rejected'", (task_id,)))

    def test_follow_up_revision_is_reviewed_again(self):
        knowledge.add_document(None, "facts.txt", b"PROJECT BUDGET 100 YUAN")
        answers = iter([json.dumps(["PROJECT BUDGET"]), "Budget uncertain.",
                        json.dumps({"approved": False, "reason": "check", "revision": "",
                                    "follow_up_query": "PROJECT BUDGET"}),
                        "Budget is 999 yuan [facts.txt, text, char 1]",
                        json.dumps({"approved": False, "reason": "wrong amount", "revision": "",
                                    "follow_up_query": ""})])
        with patch.object(engine, "model", side_effect=lambda _prompt, **_kwargs: next(answers)):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the PROJECT BUDGET?")
        item = store.task(task_id)
        self.assertNotIn("999", item["result"])
        self.assertIn("[facts.txt, text, char 1]", item["result"])
        reviews = [json.loads(e["payload"]) for e in store.rows(
            "SELECT payload FROM events WHERE task_id=? AND kind='agent_completed'", (task_id,))
                   if json.loads(e["payload"]).get("agent") == "reviewer"]
        self.assertEqual(len(reviews), 2)

    def test_schema_migrates_existing_task_database(self):
        with store.db() as connection:
            connection.execute("ALTER TABLE tasks RENAME TO legacy_tasks")
            connection.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY,goal TEXT,status TEXT,plan TEXT,"
                               "result TEXT,cursor INTEGER,cancel_requested INTEGER,created_at TEXT)")
            connection.execute("DROP TABLE legacy_tasks")
        store.init()
        columns = {row["name"] for row in store.rows("PRAGMA table_info(tasks)")}
        self.assertIn("plan_approval_required", columns)
        self.assertIn("plan_approved", columns)

    def test_follow_up_planning_receives_prior_turns(self):
        knowledge.add_document(None, "facts.txt", b"Atlas budget is 100 yuan. Atlas deadline is Friday.")
        prompts = []
        answers = iter([
            json.dumps(["Atlas budget"]), "Atlas budget is 100 yuan [facts.txt, text, char 1]",
            json.dumps({"approved": True, "reason": "ok", "revision": "", "follow_up_query": ""}),
            json.dumps(["Atlas deadline"]), "Its deadline is Friday [facts.txt, text, char 1]",
            json.dumps({"approved": True, "reason": "ok", "revision": "", "follow_up_query": ""}),
        ])

        def answer(prompt, **_kwargs):
            prompts.append(prompt)
            return next(answers)

        with patch.object(engine, "model", side_effect=answer):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the Atlas budget?")
                store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
                          (store.new_id(), task_id, "What is its deadline?"))
                store.run("UPDATE tasks SET goal=?,plan='[]',cursor=0,result='' WHERE id=?",
                          ("What is its deadline?", task_id))
                engine.resume(task_id)
        self.assertIn("What is the Atlas budget?", prompts[3])
        self.assertIn("Atlas budget is 100 yuan", prompts[3])
        self.assertIn("What is its deadline?", prompts[3])
        self.assertIn("Friday", store.task(task_id)["result"])


if __name__ == "__main__":
    unittest.main()
