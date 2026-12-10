# -*- coding: utf-8 -*-
"""External-agent delegation registry tests."""

import tempfile
import unittest
from pathlib import Path

from agentflow.delegation import agents
from agentflow.memory import agent_locations
from agentflow.persistence import store


class AgentRegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=r"D:\Develop\Pycharm\AgentFlow")
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.tmp) / "a.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.original

    def test_four_agents_no_agentflow(self):
        names = [a["name"] for a in agents.list_agents()]
        self.assertEqual(names, ["codex", "claude", "workbuddy", "doubao"])
        self.assertNotIn("agentflow", names)

    def test_workbuddy_home_dir(self):
        loc = agent_locations.discover()["workbuddy"]
        self.assertIn(".workbuddy", str(loc.data_dir))
        self.assertNotIn("AgentFlow", str(loc.data_dir))  # not the repo's .workbuddy

    def test_doubao_added(self):
        loc = agent_locations.discover().get("doubao")
        self.assertIsNotNone(loc)
        self.assertIn("Doubao", str(loc.data_dir))

    def test_delegate_unknown_agent_raises(self):
        with self.assertRaises(ValueError):
            agents.delegate("nope", "do something")

    def test_delegate_empty_task_raises(self):
        with self.assertRaises(ValueError):
            agents.delegate("codex", "  ")

    def test_enable_toggle(self):
        # default: all four enabled
        self.assertEqual(agents.enabled_names(), ["codex", "claude", "workbuddy", "doubao"])
        agents.set_enabled(["codex"])
        self.assertEqual(agents.enabled_names(), ["codex"])
        self.assertTrue(agents.list_agents()[0]["enabled"])      # codex
        self.assertFalse(agents.list_agents()[1]["enabled"])    # claude disabled
        with self.assertRaises(ValueError):
            agents.delegate("claude", "do something")
        # reset for other tests
        agents.set_enabled(["codex", "claude", "workbuddy", "doubao"])

    def test_dialogue_rejects_cli_agent(self):
        with self.assertRaises(ValueError):
            agents.dialogue("codex", ["hello"])

    def test_dialogue_requires_messages(self):
        with self.assertRaises(ValueError):
            agents.dialogue("doubao", [])

    def test_delegation_result_dict(self):
        turn = agents.AgentTurn("user", "hi")
        result = agents.DelegationResult("doubao", "sub", "answer", True, turns=[turn])
        self.assertEqual(result.as_dict()["agent"], "doubao")
        self.assertEqual(result.as_dict()["turns"][0]["role"], "user")

    def test_read_agent_memory(self):
        brief = agents.read_agent_memory("codex", limit=1)
        self.assertIsInstance(brief, str)


if __name__ == "__main__":
    unittest.main()
