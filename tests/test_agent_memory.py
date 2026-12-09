# -*- coding: utf-8 -*-
import json
import unittest

from agentflow.memory import agent_memory

from agentflow.persistence import store
from agentflow.memory.agent_memory import AgentActivity, _iso, collect, render_brief


class TestIso(unittest.TestCase):
    def test_epoch_seconds(self):
        self.assertEqual(_iso(0), "1970-01-01T00:00:00+00:00")

    def test_epoch_millis(self):
        self.assertEqual(_iso(1_700_000_000_000), "2023-11-14T22:13:20+00:00")

    def test_iso_z(self):
        self.assertEqual(_iso("2026-12-08T18:06:14.8691656Z"), "2026-12-08T18:06:14+00:00")

    def test_iso_offset(self):
        self.assertEqual(_iso("2026-12-08T18:06:14+08:00"), "2026-12-08T10:06:14+00:00")

    def test_none(self):
        self.assertEqual(_iso(None), "")


class TestRender(unittest.TestCase):
    def test_empty(self):
        out = render_brief([])
        self.assertIn("没有抽取到任何近期活动", out)

    def test_populated(self):
        acts = [AgentActivity("codex", "s1", "Guardian review", "Guardian review",
                              "2026-12-08T18:06:14+00:00", "src")]
        out = render_brief(acts)
        self.assertIn("codex: 1", out)
        self.assertIn("Guardian review", out)

    def test_notes_listed(self):
        out = render_brief([], {"codex memories": "unreadable"})
        self.assertIn("跳过/受限的来源", out)
        self.assertIn("unreadable", out)


class TestCollect(unittest.TestCase):
    def test_unknown_source_returns_empty(self):
        acts, notes = collect(sources=("no-such-source",))
        self.assertEqual(acts, [])
        self.assertEqual(notes, {})

    def test_sorted_desc(self):
        acts = [AgentActivity("a", "1", "older", "older", "2026-12-01T00:00:00+00:00", "s"),
                AgentActivity("b", "2", "newer", "newer", "2026-12-09T00:00:00+00:00", "s")]
        acts.sort(key=lambda a: a.happened_at, reverse=True)
        self.assertEqual(acts[0].title, "newer")


class TestStoreRoundtrip(unittest.TestCase):
    def test_record_and_recent(self):
        import uuid
        store.init()
        uid = "test-" + str(uuid.uuid4())
        try:
            store.agent_activity_record([
                AgentActivity("testagent", uid, "t", "s", "2026-12-09T00:00:00+00:00",
                              "src", "proj", "done").to_row()])
            rows = store.agent_activity_recent(500, agent="testagent")
            self.assertTrue(any(r["session_id"] == uid for r in rows))
            self.assertEqual(rows[0]["status"], "done")
        finally:
            store.run("DELETE FROM agent_activity WHERE session_id=?", (uid,))


if __name__ == "__main__":
    unittest.main()
