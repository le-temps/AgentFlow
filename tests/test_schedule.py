"""Scheduled follow-up tests."""

import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agentflow.persistence import store

from agentflow.scheduling import schedule


def _setup():
    temp = tempfile.TemporaryDirectory()
    old = store.DB_PATH
    store.DB_PATH = Path(temp.name) / "sched.sqlite3"
    store.init()
    return temp, old


def test_create_view_list():
    temp, old = _setup()
    try:
        created = schedule.create("日报", "每天写日报", "FREQ=DAILY;COUNT=1")
        assert created["title"] == "日报"
        assert created["active"] is True
        assert schedule.view(created["id"])["rrule"] == "FREQ=DAILY;COUNT=1"
        assert len(schedule.list_schedules()) == 1
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_edit_pause_resume_delete():
    temp, old = _setup()
    try:
        created = schedule.create("提醒", "提醒", "FREQ=DAILY;COUNT=1")
        paused = schedule.edit(created["id"], "pause")
        assert paused["active"] is False
        assert schedule.list_schedules(active=True) == []
        resumed = schedule.edit(created["id"], "resume")
        assert resumed["active"] is True
        deleted = schedule.edit(created["id"], "delete")
        assert deleted["deleted"] is True
        with pytest.raises(ValueError):
            schedule.view(created["id"])
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_desktop_schedule_due_claim_and_repeat():
    temp, old = _setup()
    try:
        now = datetime.now(timezone.utc)
        first = now + timedelta(minutes=1)
        created = schedule.create_desktop("日报", "检查进度", first.isoformat(), "daily")
        assert schedule.due(now) == []
        assert len(schedule.due(first + timedelta(seconds=1))) == 1
        assert schedule.claim(created["id"], created["next_run_at"], "task-1", first + timedelta(seconds=1))
        updated = schedule.view(created["id"])
        assert updated["last_task_id"] == "task-1"
        assert updated["next_run_at"] == schedule._iso(first + timedelta(days=1))
        assert schedule.due(first + timedelta(seconds=1)) == []
    finally:
        store.DB_PATH = old
        temp.cleanup()
