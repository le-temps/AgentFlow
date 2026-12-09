"""Tool approval: gated tools request a user decision and honor it."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine

from agentflow.persistence import store

from agentflow.runtime import python_harness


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
        self.assertIn("save_note", [tool["name"] for tool in registry.schemas()])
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

    def test_approval_decision_is_single_use(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('once','g','waiting_approval')")
        approval_id = store.request_approval("once", "save_note", "write", '{}')
        self.assertTrue(store.try_decide_approval("once", approval_id, "approved"))
        self.assertFalse(store.try_decide_approval("once", approval_id, "approved"))

    def test_save_note_deferred_approval_cycle(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('t','g','completed')")
        registry = engine._personal_tools("t", "public")
        # First call pauses the turn with a pending approval (no blocking).
        with self.assertRaises(python_harness.ApprovalPending) as raised:
            registry.execute("save_note", json.dumps({"content": "hi"}))
        approval_id = raised.exception.approval_id
        self.assertTrue(store.one("SELECT id FROM approvals WHERE id=?", (approval_id,)))
        # User decides "approved"; a resumed registry replays the decision.
        store.decide_approval(approval_id, "approved")
        resumed = engine._personal_tools("t", "public", pre_approved={"save_note": "approved"})
        result = resumed.execute("save_note", json.dumps({"content": "hi"}))
        self.assertTrue(result["saved"].endswith(".txt"))

    def test_read_only_mode_does_not_offer_mutating_tools_or_secrets(self):
        store.run("INSERT INTO tasks(id,goal,status,permission_mode) "
                  "VALUES('readonly','g','completed','read_only')")
        store.credential_set("api-key", "secret-value")
        tools = engine._personal_tools("readonly", "public")
        advertised = {tool["name"] for tool in tools.schemas()}
        for name in ("storage_set", "core_memory_set", "schedule_create", "schedule_edit",
                     "team_task_create", "team_task_update", "deliver_file", "get_credential"):
            self.assertNotIn(name, advertised)
        with self.assertRaises(PermissionError):
            tools.execute("schedule_create", json.dumps({"title": "x", "prompt": "y", "rrule": "z"}))
        self.assertEqual(tools.execute("credential_available", '{"name":"api-key"}'),
                         {"available": True})


if __name__ == "__main__":
    unittest.main()
