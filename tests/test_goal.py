"""Same-session goal domain tests."""

import tempfile
from pathlib import Path

import pytest

from agentflow.memory import goal

from agentflow.persistence import store


def _setup():
    temp = tempfile.TemporaryDirectory()
    old = store.DB_PATH
    store.DB_PATH = Path(temp.name) / "goals.sqlite3"
    store.init()
    store.run("INSERT INTO tasks(id,goal,status) VALUES('t1','g','running')")
    return temp, old


def test_create_and_get_goal():
    temp, old = _setup()
    try:
        created = goal.create("t1", "完成某个长期目标", max_goal_rounds=10)
        assert created["objective"] == "完成某个长期目标"
        assert created["phase"] == "active"
        assert created["revision"] == 1
        assert goal.get("t1")["id"] == created["id"]
        assert goal.get("other-task") is None
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_update_goal_cas_and_lifecycle():
    temp, old = _setup()
    try:
        created = goal.create("t1", "目标")
        paused = goal.update("t1", created["id"], 1, "pause")
        assert paused["phase"] == "paused" and paused["revision"] == 2
        resumed = goal.update("t1", created["id"], 2, "resume")
        assert resumed["phase"] == "active" and resumed["revision"] == 3
        edited = goal.update("t1", created["id"], 3, "edit", objective="新目标")
        assert edited["objective"] == "新目标" and edited["revision"] == 4
        with pytest.raises(ValueError):
            goal.update("t1", created["id"], 4, "blocked")
        blocked = goal.update("t1", created["id"], 4, "blocked", blocked_reason="缺少依赖")
        assert blocked["phase"] == "blocked" and blocked["blocked_reason"] == "缺少依赖"
        completed = goal.update("t1", created["id"], 5, "complete")
        assert completed["phase"] == "complete"
        # CAS: stale revision is rejected.
        with pytest.raises(ValueError):
            goal.update("t1", created["id"], 5, "complete")
    finally:
        store.DB_PATH = old
        temp.cleanup()
