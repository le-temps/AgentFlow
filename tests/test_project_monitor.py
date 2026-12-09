"""Project monitoring must be quiet on baseline and exactly once per change."""

import subprocess
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from agentflow.infra import workspace
from agentflow.persistence import store
from agentflow.scheduling import project_monitor


@pytest.fixture
def monitored_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "monitor.sqlite3")
    store.init()
    root = tmp_path / "project"
    root.mkdir()
    space = workspace.create("Monitor test project", str(root))
    target = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status,workspace_id) VALUES(?,?,'completed',?)",
              (target, "项目讨论", space["id"]))
    return root, space["id"], target


def _scheduled_time(item):
    return datetime.fromisoformat(item["next_check_at"]) + timedelta(seconds=1)


def _messages(task_id):
    return store.rows("SELECT role,body,origin FROM messages WHERE task_id=? ORDER BY rowid", (task_id,))


def test_baseline_is_quiet_and_completed_task_is_delivered_once(monitored_workspace):
    _, workspace_id, target = monitored_workspace
    now = datetime.now(timezone.utc)
    existing = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status,workspace_id) VALUES(?,?,'completed',?)",
              (existing, "既有任务", workspace_id))
    store.event(existing, "completed", {"result": "already done"})
    item = project_monitor.create("进展", workspace_id, target, 15, now)

    first = _scheduled_time(item)
    assert project_monitor.process_due(first) == 1
    assert _messages(target) == []

    changed = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status,workspace_id) VALUES(?,?,'completed',?)",
              (changed, "新完成的任务", workspace_id))
    store.event(changed, "completed", {"result": "done"})
    next_run = _scheduled_time(project_monitor._view(item["id"]))
    assert project_monitor.process_due(next_run) == 1
    assert project_monitor.process_due(next_run) == 0
    messages = _messages(target)
    assert len(messages) == 1
    assert messages[0]["role"] == "assistant"
    assert messages[0]["origin"] == "proactive"
    assert "新完成的任务" in messages[0]["body"]
    assert "既有任务" not in messages[0]["body"]
    assert len(store.rows("SELECT id FROM events WHERE task_id=? AND kind='proactive_update'", (target,))) == 1


def test_new_git_commit_produces_one_update(monitored_workspace):
    root, workspace_id, target = monitored_workspace

    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    git("init")
    git("config", "user.email", "monitor@example.test")
    git("config", "user.name", "Monitor Test")
    (root / "readme.txt").write_text("first", encoding="utf-8")
    git("add", "readme.txt")
    git("commit", "-m", "first commit")
    item = project_monitor.create("代码进展", workspace_id, target, 15)
    (root / "readme.txt").write_text("second", encoding="utf-8")
    git("add", "readme.txt")
    git("commit", "-m", "second commit")

    at = _scheduled_time(item)
    assert project_monitor.process_due(at) == 1
    assert project_monitor.process_due(at) == 0
    messages = _messages(target)
    assert len(messages) == 1
    assert "second commit" in messages[0]["body"]
    assert "first commit" not in messages[0]["body"]


def test_target_must_belong_to_workspace_and_can_be_paused(monitored_workspace, tmp_path):
    _, workspace_id, target = monitored_workspace
    other = workspace.create("Another monitor project", str(tmp_path))
    with pytest.raises(ValueError, match="selected workspace"):
        project_monitor.create("wrong", other["id"], target)
    item = project_monitor.create("progress", workspace_id, target)
    assert project_monitor.action(item["id"], "pause")["active"] is False
    assert project_monitor.due(_scheduled_time(item)) == []
    assert project_monitor.action(item["id"], "resume")["active"] is True


def test_ordinary_chat_completion_is_not_project_progress(monitored_workspace):
    _, workspace_id, target = monitored_workspace
    item = project_monitor.create("progress", workspace_id, target, 15)
    chat = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status,mode,route,workspace_id) "
              "VALUES(?,?,'completed','chat','chat',?)", (chat, "你好", workspace_id))
    store.event(chat, "completed", {"result": "你好"})
    assert project_monitor.process_due(_scheduled_time(item)) == 1
    assert _messages(target) == []


def test_existing_messages_table_gets_origin_column(tmp_path, monkeypatch):
    database = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE messages (id TEXT PRIMARY KEY,task_id TEXT,role TEXT,"
                           "body TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    monkeypatch.setattr(store, "DB_PATH", database)
    store.init()
    assert "origin" in {row["name"] for row in store.rows("PRAGMA table_info(messages)")}
