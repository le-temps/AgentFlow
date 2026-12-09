"""Document access control: confidential sources must not leak to low-clearance tasks."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine

from agentflow.persistence import store

from agentflow.retrieval import knowledge


def _mock_model(prompt, on_delta=None):
    if prompt.startswith("Return ONLY a JSON array"):
        return json.dumps(["salary"])
    if prompt.startswith("Review the draft"):
        return json.dumps({"approved": True, "reason": "x", "revision": "",
                           "follow_up_query": ""})
    answer = prompt.split("Evidence:\n", 1)[-1].strip()
    if on_delta:
        on_delta(answer)
    return answer


class AccessTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "agentflow.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.original
        self.temp.cleanup()

    def test_search_filters_by_clearance(self):
        knowledge.add_document(None, "public.txt", "公开薪资预算是人民币一百万元。".encode())
        knowledge.add_document(None, "secret.txt", "绝密薪资方案：年薪六十万元。".encode(),
                               access_level="secret")
        public_hits = knowledge.search("薪资", clearance="public")
        self.assertNotIn("secret.txt", [h["document"] for h in public_hits])
        self.assertIn("public.txt", [h["document"] for h in public_hits])
        secret_hits = knowledge.search("薪资", clearance="secret")
        self.assertIn("secret.txt", [h["document"] for h in secret_hits])

    def test_same_content_different_level_stays_distinct(self):
        public_id = knowledge.add_document(None, "policy.txt", "薪资方案公开说明。".encode(),
                                           access_level="public")
        secret_id = knowledge.add_document(None, "policy.txt", "薪资方案公开说明。".encode(),
                                           access_level="secret")
        self.assertNotEqual(public_id, secret_id)
        self.assertEqual(store.one("SELECT access_level FROM documents WHERE id=?",
                                   (secret_id,))["access_level"], "secret")
        public_hits = knowledge.search("薪资", clearance="public")
        hit_docs = {h["document_id"] for h in public_hits}
        self.assertIn(public_id, hit_docs)
        self.assertNotIn(secret_id, hit_docs)

    def test_task_at_public_clearance_does_not_leak_secret_source(self):
        knowledge.add_document(None, "secret.txt", b"Salary plan: 600000 yuan.",
                               access_level="secret")
        knowledge.add_document(None, "faq.txt", b"FAQ covers benefits but not salary.")
        with patch.object(engine, "model", side_effect=_mock_model):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the salary plan?")
        item = store.task(task_id)
        self.assertEqual(item["status"], "completed")
        self.assertNotIn("600000", item["result"])
        self.assertNotIn("secret.txt", item["result"])

    def test_task_with_secret_clearance_can_read_secret_source(self):
        knowledge.add_document(None, "secret.txt", b"Salary plan: 600000 yuan.",
                               access_level="secret")
        with patch.object(engine, "model", side_effect=_mock_model):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("What is the salary plan?", access_level="secret")
        item = store.task(task_id)
        self.assertIn("600000", item["result"])
        self.assertIn("secret.txt", item["result"])

    def test_unknown_clearance_fails_closed(self):
        knowledge.add_document(None, "secret.txt", b"Salary plan: 600000 yuan.",
                               access_level="secret")
        hits = knowledge.search("salary", clearance="top-secret")
        self.assertNotIn("secret.txt", [h["document"] for h in hits])

    def test_schema_migrates_existing_task_database(self):
        with store.db() as connection:
            connection.execute("ALTER TABLE tasks RENAME TO legacy_tasks")
            connection.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY,goal TEXT,status TEXT,plan TEXT,"
                               "result TEXT,cursor INTEGER,cancel_requested INTEGER,created_at TEXT)")
            connection.execute("DROP TABLE legacy_tasks")
        store.init()
        columns = {row["name"] for row in store.rows("PRAGMA table_info(tasks)")}
        self.assertIn("access_level", columns)


if __name__ == "__main__":
    unittest.main()
