"""Composer command endpoints and per-conversation model selection."""

import io
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from agentflow import engine

from agentflow.persistence import store
from agentflow.app import app


def _task(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", Path(tmp_path) / "commands.sqlite3")
    store.init()
    store.run("INSERT INTO tasks(id,goal,status,mode,route) VALUES('conversation','原始目标','completed','agent','agent')")
    for index, (role, body) in enumerate([
        ("user", "先研究资料"), ("assistant", "已经找到资料"),
        ("user", "然后写摘要"), ("assistant", "摘要已经写好")]):
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?, 'conversation', ?, ?)",
                  (f"message-{index}", role, body))
    return TestClient(app)


def test_composer_commands_persist_and_export(tmp_path, monkeypatch):
    client = _task(tmp_path, monkeypatch)
    assert client.get("/api/tasks/conversation/goal").json() is None
    goal = client.put("/api/tasks/conversation/goal", json={"objective": "完成报告"})
    assert goal.status_code == 200
    assert client.get("/api/tasks/conversation/goal").json()["objective"] == "完成报告"
    assert client.patch("/api/tasks/conversation/permissions", json={
        "access_level": "internal", "require_plan_approval": True, "permission_mode": "full"}).json() == {
            "access_level": "internal", "require_plan_approval": True, "permission_mode": "full"}
    assert client.put("/api/tasks/conversation/model", json={"model_name": "test-model"}).json() == {
        "model_name": "test-model"}
    feedback = client.post("/api/tasks/conversation/feedback", json={"rating": "positive", "comment": "有帮助"})
    assert feedback.status_code == 200
    compacted = client.post("/api/tasks/conversation/compact")
    assert compacted.status_code == 200
    assert compacted.json()["compacted"] is True
    item = store.task("conversation")
    assert item["access_level"] == "internal"
    assert item["plan_approval_required"] == 1
    assert item["permission_mode"] == "full"
    assert item["model_name"] == "test-model"
    assert item["conversation_summary"]
    assert item["conversation_summary_through"] == 2
    context = engine._context_messages(item)
    assert context[0]["role"] == "system"
    assert any("完成报告" in message["body"] for message in context)
    assert "先研究资料" not in str(context[1:])
    assert context[-1]["body"] == "摘要已经写好"
    assert client.post("/api/tasks/conversation/compact").json()["compacted"] is False
    exported = client.get("/api/tasks/conversation/export")
    assert exported.status_code == 200
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        assert set(archive.namelist()) == {"conversation.md", "events.json", "metadata.json"}
        assert "然后写摘要" in archive.read("conversation.md").decode("utf-8")


def test_model_command_controls_actual_agent_call(tmp_path, monkeypatch):
    _task(tmp_path, monkeypatch)
    store.run("UPDATE tasks SET model_name='selected-model' WHERE id='conversation'")
    seen = []
    monkeypatch.setattr(engine, "model", lambda prompt, on_delta=None, model_name=None: seen.append(model_name) or "ok")
    result = engine.invoke("conversation", "assistant", "请回答")
    assert result.output == "ok"
    assert seen == ["selected-model"]


def test_settings_reject_changes_during_active_turn(tmp_path, monkeypatch):
    client = _task(tmp_path, monkeypatch)
    store.run("UPDATE tasks SET status='running' WHERE id='conversation'")
    assert client.put("/api/tasks/conversation/model", json={"model_name": "other"}).status_code == 409
    assert client.patch("/api/tasks/conversation/permissions", json={"access_level": "secret"}).status_code == 409
    assert client.post("/api/tasks/conversation/compact").status_code == 409


def test_permission_presets_gate_write_tools(tmp_path, monkeypatch):
    _task(tmp_path, monkeypatch)
    store.run("UPDATE tasks SET permission_mode='read_only' WHERE id='conversation'")
    read_only = engine._personal_tools("conversation", "public")
    assert "save_note" not in [tool["name"] for tool in read_only.schemas()]
    store.run("UPDATE tasks SET permission_mode='full' WHERE id='conversation'")
    full = engine._personal_tools("conversation", "public")
    assert "save_note" in [tool["name"] for tool in full.schemas()]
    assert full.approve is None
