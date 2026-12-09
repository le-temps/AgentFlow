"""Specialist profiles use AgentFlow's gateway and existing delegation tools."""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from agentflow import engine

from agentflow.infra import digital_humans

from agentflow.persistence import store

from agentflow.runtime import python_harness


class FakeGateway:
    def __init__(self, reply="完成分析"):
        self.reply = reply
        self.calls = []

    def complete(self, messages, tools):
        self.calls.append((messages, tools))
        return python_harness.ModelReply(self.reply)


def test_profiles_have_distinct_roles_and_separate_system_instructions():
    registry = python_harness.AgentRegistry()
    gateways = []

    def factory(model_name):
        assert model_name == "chosen-model"
        gateway = FakeGateway()
        gateways.append(gateway)
        return gateway

    digital_humans.register_profiles(registry, "chosen-model", "Workspace: demo", factory)
    assert [agent["name"] for agent in registry.catalog()] == ["dev", "qa", "ops", "pm", "writer"]
    assert registry.invoke("qa", "检查失败原因") == "完成分析"
    messages, tools = gateways[0].calls[0]
    assert tools == []
    assert "QA engineer" in messages[0]["content"]
    assert "Workspace: demo" in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": "检查失败原因"}


def test_profile_rejects_empty_task_and_empty_model_answer():
    with pytest.raises(ValueError, match="task must not be empty"):
        digital_humans.run_profile(digital_humans.PROFILES[0], "  ", FakeGateway())
    with pytest.raises(ValueError, match="empty answer"):
        digital_humans.run_profile(digital_humans.PROFILES[0], "分析代码", FakeGateway(" "))


def test_engine_delegation_exposes_digital_humans():
    with tempfile.TemporaryDirectory() as directory:
        previous = store.DB_PATH
        try:
            store.DB_PATH = Path(directory) / "agentflow.sqlite3"
            store.init()
            store.run("INSERT INTO tasks(id,goal,status,model_name) VALUES('digital','test','completed','chosen-model')")
            with patch.object(digital_humans, "run_profile", return_value="测试建议") as invoke:
                tools = engine._personal_tools("digital", "public")
                names = [item["name"] for item in tools.execute("list_agents", "{}")]
                assert {"dev", "qa", "ops", "pm", "writer"}.issubset(names)
                result = tools.execute("delegate_agent", json.dumps({"agent": "qa", "task": "分析回归风险"}))
                assert result == {"agent": "qa", "output": "测试建议"}
                assert invoke.call_args.args[0].name == "qa"
                assert invoke.call_args.args[1] == "分析回归风险"
                assert invoke.call_args.args[2].model_name == "chosen-model"
        finally:
            store.DB_PATH = previous
