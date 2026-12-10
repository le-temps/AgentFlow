# -*- coding: utf-8 -*-
"""External-agent delegation registry tests."""

import unittest

from agentflow.delegation import agents
from agentflow.memory import agent_locations


class AgentRegistryTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
