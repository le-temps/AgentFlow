"""Team task board tests."""

import tempfile
from pathlib import Path

import pytest

from agentflow.collaboration import team

from agentflow.persistence import store


def _setup():
    temp = tempfile.TemporaryDirectory()
    old = store.DB_PATH
    store.DB_PATH = Path(temp.name) / "team.sqlite3"
    store.init()
    return temp, old


def test_create_get_list():
    temp, old = _setup()
    try:
        created = team.create("任务一", "描述", blocked_by=["x"], write_scopes=["src/"])
        assert created["subject"] == "任务一"
        assert created["status"] == "pending"
        assert created["revision"] == 1
        assert created["blocked_by"] == ["x"]
        assert team.get(created["id"])["description"] == "描述"
        assert len(team.list_tasks()) == 1
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_update_cas_lifecycle():
    temp, old = _setup()
    try:
        created = team.create("任务", "")
        claimed = team.update(created["id"], 1, "claim", owner="lead")
        assert claimed["status"] == "in_progress" and claimed["owner"] == "lead"
        completed = team.update(created["id"], 2, "complete")
        assert completed["status"] == "completed"
        with pytest.raises(ValueError):
            team.update(created["id"], 2, "complete")  # stale revision
        team.update(created["id"], 3, "delete")
        assert team.list_tasks() == []
    finally:
        store.DB_PATH = old
        temp.cleanup()
