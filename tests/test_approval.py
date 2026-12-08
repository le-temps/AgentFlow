"""Tool approval: gated tools request a user decision and honor it."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine, python_harness, store


class ApprovalTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "agentflow.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.original
        self.temp.cleanup()

    def test_gated_tool_calls_approve_and_honors_it(self):
        decisions = []
        registry = python_harness.ToolRegistry(
            approve=lambda name, effect, _args: decisions.append((name, effect)) or True)
        registry.register(python_harness.Tool(
            "save_note", "write a note",
            {"type": "object", "properties": {"content": {"type": "string"}},
             "required": ["content"], "additionalProperties": False},
            lambda _args: {"ok": True}, effect="write"))
        self.assertNotIn("save_note", [tool["name"] for tool in registry.schemas()])
        self.assertEqual(registry.execute("save_note", json.dumps({"content": "x"})), {"ok": True})
        self.assertEqual(decisions, [("save_note", "write")])

    def test_gated_tool_denied_raises_permission_error(self):
        registry = python_harness.ToolRegistry(approve=lambda *_args: False)
        registry.register(python_harness.Tool(
            "save_note", "write", {"type": "object", "properties": {}}, lambda _args: None, effect="write"))
        with self.assertRaises(PermissionError):
            registry.execute("save_note", "{}")

    def test_store_approval_round_trip(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('t','g','completed')")
        approval_id = store.request_approval("t", "save_note", "write", '{"content":"x"}')
        self.assertEqual([a["tool"] for a in store.pending_approvals("t")], ["save_note"])
        store.decide_approval(approval_id, "approved")
        self.assertEqual(store.pending_approvals("t"), [])
        self.assertEqual(store.one("SELECT decision FROM approvals WHERE id=?", (approval_id,))["decision"],
                         "approved")

    def test_save_note_requires_user_approval_end_to_end(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('t','g','completed')")
        registry = engine._personal_tools("t", "public")
        self.assertNotIn("save_note", [tool["name"] for tool in registry.schemas()])
        result = {}

        def approve_later():
            for _ in range(100):
                pending = store.pending_approvals("t")
                if pending:
                    store.decide_approval(pending[0]["id"], "approved")
                    return
                time.sleep(0.02)

        with patch.object(engine.time, "sleep", return_value=None):
            thread = threading.Thread(target=approve_later, daemon=True)
            thread.start()
            result["value"] = registry.execute("save_note", json.dumps({"content": "hi"}))
            thread.join(timeout=2)
        self.assertTrue(result["value"]["saved"].endswith(".txt"))


if __name__ == "__main__":
    unittest.main()
