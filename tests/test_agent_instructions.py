"""Workspace instruction loading tests."""

import tempfile
from pathlib import Path

from agentflow.infra import context

from agentflow.workflow import agent_instructions


def test_load_reads_bounded_instructions():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "AGENTS.md").write_text("# 项目规则\n做 X。", encoding="utf-8")
        (root / "CLAUDE.md").write_text("做 Y。", encoding="utf-8")
        loaded = agent_instructions.load(root)
        assert "做 X" in loaded
        assert "做 Y" in loaded
        assert loaded.startswith("Workspace instructions:")


def test_load_skips_oversized_and_missing():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "AGENTS.md").write_text("x" * (agent_instructions.MAX_SOURCE_BYTES + 1), encoding="utf-8")
        assert agent_instructions.load(root) == ""


def test_build_context_includes_skill_summary():
    result = context.build_context()
    assert isinstance(result, str)
    assert "Available skills" in result
