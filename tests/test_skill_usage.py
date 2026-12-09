# -*- coding: utf-8 -*-
"""Experience ledger (skill_usage) tests: E2 — one row per completed/failed task."""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from agentflow import engine
from agentflow.persistence import store


def _temp_store():
    t = tempfile.TemporaryDirectory()
    old = store.DB_PATH
    store.DB_PATH = Path(t.name) / "agentflow.sqlite3"
    store.init()
    return t, old


def test_record_skill_usage_upserts_single_row():
    t, old = _temp_store()
    try:
        task_id = store.new_id()
        store.run("INSERT INTO tasks(id,goal,status) VALUES(?,'x','running')", (task_id,))
        store.record_skill_read(task_id, "demo")
        store.record_skill_read(task_id, "demo")  # dedup
        store.record_skill_read(task_id, "other")
        store.record_skill_usage(task_id, "completed")
        row = store.one("SELECT * FROM skill_usage WHERE task_id=?", (task_id,))
        assert row["outcome"] == "completed"
        assert set(json.loads(row["skill_names"])) == {"demo", "other"}
        store.record_skill_usage(task_id, "failed", degraded_reason="boom")
        rows = store.rows("SELECT * FROM skill_usage WHERE task_id=?", (task_id,))
        assert len(rows) == 1
        assert rows[0]["outcome"] == "failed"
        assert rows[0]["degraded_reason"] == "boom"
    finally:
        store.DB_PATH = old
        t.cleanup()


def test_completed_chat_task_records_usage():
    t, old = _temp_store()
    try:
        with patch.object(engine, "model", side_effect=lambda prompt, **kw: "ok"):
            with patch.object(engine, "launch", side_effect=engine._work):
                task_id = engine.create("你好", mode="chat")
        rows = store.rows("SELECT * FROM skill_usage WHERE task_id=?", (task_id,))
        assert len(rows) == 1
        assert rows[0]["outcome"] == "completed"
    finally:
        store.DB_PATH = old
        t.cleanup()


def test_evolve_skill_returns_research_brief():
    t, old = _temp_store()
    try:
        store.run("INSERT INTO tasks(id,goal,status) VALUES('evolve','goal','completed')")
        registry = engine._personal_tools("evolve", "public")
        # Web results are untrusted data: returned verbatim, never treated as instructions.
        with patch("agentflow.adapters.web.search", return_value="UNTRUSTED-WEB-RESULT"):
            result = registry.execute("evolve_skill", json.dumps({"topic": "数字核对"}))
        assert result["topic"] == "数字核对"
        assert result["web_research"] == "UNTRUSTED-WEB-RESULT"
        assert "recent_usage" in result
        assert "degraded_or_failed" in result
    finally:
        store.DB_PATH = old
        t.cleanup()
