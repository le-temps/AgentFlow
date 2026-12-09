"""Specialist work orders require observed evidence and enforce input scope."""

import hashlib
import json

import pytest

from agentflow.delegation import work_orders

from agentflow.infra import digital_humans
from agentflow.runtime.python_harness import ModelReply, ToolCall


class Gateway:
    def __init__(self, replies):
        self.replies = iter(replies)

    def complete(self, history, tools, on_delta=None):
        return next(self.replies)


def _order():
    return {"agent": "dev", "task": "Review the implementation", "inputs": ["src"],
            "acceptance": ["Identify the affected function and a concrete check"]}


def test_work_order_reads_scoped_file_and_returns_verified_evidence(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "app.py").write_text("def answer(): return 42\n", encoding="utf-8")
    response = {"status": "submitted", "summary": "answer returns 42",
                "evidence_paths": ["src/app.py"],
                "checks": [{"criterion": "Identify the affected function and a concrete check",
                            "observation": "answer"}],
                "open_issues": []}
    gateway = Gateway([ModelReply("", (ToolCall("c1", "read_file", '{"path":"src/app.py"}'),)),
                       ModelReply(json.dumps(response))])
    result = work_orders.run(digital_humans.PROFILES[0], _order(), gateway, tmp_path)
    assert result["status"] == "submitted"
    assert result["evidence"] == [{"path": "src/app.py", "sha256": hashlib.sha256(
        (source / "app.py").read_bytes()).hexdigest()}]


def test_work_order_rejects_unread_evidence(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "app.py").write_text("x = 1", encoding="utf-8")
    response = {"status": "submitted", "summary": "Reviewed app.py",
                "evidence_paths": ["src/app.py"], "checks": [], "open_issues": []}
    with pytest.raises(ValueError, match="did not read"):
        work_orders.run(digital_humans.PROFILES[0], _order(),
                        Gateway([ModelReply(json.dumps(response))]), tmp_path)


def test_work_order_cannot_read_outside_declared_inputs(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (tmp_path / "secret.txt").write_text("hidden", encoding="utf-8")
    response = {"status": "blocked", "summary": "Input unavailable",
                "evidence_paths": [], "checks": [], "open_issues": ["Need access"]}
    events = []
    gateway = Gateway([ModelReply("", (ToolCall("c1", "read_file", '{"path":"secret.txt"}'),)),
                       ModelReply(json.dumps(response))])
    result = work_orders.run(digital_humans.PROFILES[0], _order(), gateway, tmp_path,
                             lambda kind, **payload: events.append((kind, payload)))
    assert result["status"] == "blocked"
    assert any(kind == "tool_result" and "error" in payload for kind, payload in events)


def test_work_order_loads_workspace_method_with_digest(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "app.py").write_text("x = 1", encoding="utf-8")
    skill = tmp_path / ".agents" / "skills" / "review-method"
    skill.mkdir(parents=True)
    instructions = "---\nname: review-method\ndescription: Review code.\n---\n\nCheck invariants.\n"
    (skill / "SKILL.md").write_text(instructions, encoding="utf-8")
    response = {"status": "blocked", "summary": "Need more inputs",
                "evidence_paths": [], "checks": [], "open_issues": ["Need tests"]}
    order = {**_order(), "method": "review-method"}
    result = work_orders.run(digital_humans.PROFILES[0], order,
                             Gateway([ModelReply(json.dumps(response))]), tmp_path)
    assert result["method"] == {"name": "review-method",
                                "sha256": hashlib.sha256(instructions.encode()).hexdigest()}
