"""External coding-agent providers are explicit, isolated and return final text only."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agentflow import engine

from agentflow.delegation import external_agents


class ExternalAgentsTest(unittest.TestCase):
    def test_codex_uses_fixed_read_only_command_and_scrubs_credentials(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                external_agents, "WORKSPACES", Path(directory)), patch.dict(
                "os.environ", {"AGENTFLOW_MODEL_API_KEY": "private-key", "OPENAI_API_KEY": "other-key"}):
            observed = {}

            def fake_run(argv, **kwargs):
                observed.update(argv=argv, kwargs=kwargs)
                answer = Path(argv[argv.index("--output-last-message") + 1])
                answer.write_text("Reviewed the task.", encoding="utf-8")
                return SimpleNamespace(returncode=0, stderr="")

            with patch.object(external_agents.subprocess, "run", side_effect=fake_run):
                answer = external_agents.run_codex("abc123", "Review this task", ["codex-bin"],
                                                   source_root=Path(directory))
        self.assertEqual(answer, "Reviewed the task.")
        self.assertIn("read-only", observed["argv"])
        self.assertEqual(observed["argv"][observed["argv"].index("-C") + 1],
                         str(Path(directory).resolve()))
        self.assertEqual(observed["kwargs"]["input"], "Review this task")
        self.assertFalse(observed["kwargs"]["shell"])
        self.assertNotIn("AGENTFLOW_MODEL_API_KEY", observed["kwargs"]["env"])
        self.assertNotIn("OPENAI_API_KEY", observed["kwargs"]["env"])

    def test_claude_requires_strict_success_and_read_only_tools(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
                external_agents, "WORKSPACES", Path(directory)):
            observed = {}

            def fake_run(argv, **kwargs):
                observed.update(argv=argv, kwargs=kwargs)
                return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({
                    "type": "result", "subtype": "success", "is_error": False,
                    "result": "The answer is 4.",
                }))

            with patch.object(external_agents.subprocess, "run", side_effect=fake_run):
                answer = external_agents.run_claude("abc123", "Compute 2+2", ["claude-bin"])
        self.assertEqual(answer, "The answer is 4.")
        self.assertIn("plan", observed["argv"])
        self.assertIn("Read,Glob,Grep", observed["argv"])
        self.assertFalse(observed["kwargs"]["shell"])

    def test_coding_agents_are_registered_only_when_explicitly_enabled(self):
        with patch.dict("os.environ", {"AGENTFLOW_EXTERNAL_AGENTS": "codex"}), patch.object(
                external_agents, "available", return_value={"codex": ["codex-bin"],
                                                           "claude": ["claude-bin"]}), patch.object(
                external_agents, "run_codex", return_value="done"), patch.object(
                engine, "emit"):
            registry = engine._personal_tools("abc123", "public")
            names = [agent["name"] for agent in registry.execute("list_agents", "{}")]
            self.assertIn("codex", names)
            self.assertNotIn("claude", names)
            self.assertEqual(registry.execute("delegate_agent", json.dumps({
                "agent": "codex", "task": "Check this",}))['output'], "done")


if __name__ == "__main__":
    unittest.main()
