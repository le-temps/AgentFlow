"""Desktop workspace grouping and API behavior."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agentflow.infra import workspace

from agentflow.persistence import store
from agentflow.app import app


def test_workspace_dialog_api_creates_group_and_rejects_duplicate(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", Path(tmp_path) / "workspaces.sqlite3")
    store.init()
    client = TestClient(app)
    assert [item["name"] for item in client.get("/api/workspaces").json()] == ["AgentFlow"]
    folder = tmp_path / "research"
    folder.mkdir()
    created = client.post("/api/workspaces", json={"name": "研究项目", "path": str(folder)})
    assert created.status_code == 200
    assert created.json()["name"] == "研究项目"
    assert created.json()["path"] == str(folder.resolve())
    assert len(client.get("/api/workspaces").json()) == 2
    assert client.post("/api/workspaces", json={"name": "研究项目", "path": str(folder)}).status_code == 422
    assert client.post("/api/workspaces", json={"name": "不存在", "path": str(tmp_path / "missing")}).status_code == 422


def test_existing_tasks_keep_default_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", Path(tmp_path) / "workspaces.sqlite3")
    store.init()
    store.run("INSERT INTO tasks(id,goal,status) VALUES('old','旧会话','completed')")
    assert store.task("old")["workspace_id"] == "agentflow"
    assert workspace.list_workspaces()[0]["id"] == "agentflow"


def test_workspace_tools_use_selected_directory(tmp_path, monkeypatch):
    from agentflow import engine

    monkeypatch.setattr(store, "DB_PATH", Path(tmp_path) / "workspaces.sqlite3")
    store.init()
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "sample.txt").write_text("sample", encoding="utf-8")
    selected = workspace.create("项目", str(folder))
    store.run("INSERT INTO tasks(id,goal,status,workspace_id) VALUES('task','检查','queued',?)",
              (selected["id"],))
    registry = engine._personal_tools("task", "public")
    entries = registry.execute("list_files", '{"path":"."}')
    assert "sample.txt" in str(entries)
    assert registry.execute("workspace_info", "{}")["root"] == str(folder.resolve())
    with pytest.raises(PermissionError):
        registry.execute("list_files", '{"path":".."}')
