"""Core memory (MemGPT-style) tests."""

import tempfile
from pathlib import Path

from agentflow.persistence import store

from agentflow.runtime import python_harness


def _setup():
    temp = tempfile.TemporaryDirectory()
    old = store.DB_PATH
    store.DB_PATH = Path(temp.name) / "mem.sqlite3"
    store.init()
    store.run("INSERT INTO tasks(id,goal,status) VALUES('t1','g','running')")
    return temp, old


def test_core_memory_set_get_render():
    temp, old = _setup()
    try:
        store.core_memory_set("t1", "human", "用户偏好中文回复")
        store.core_memory_set("t1", "goal", "整理财报")
        blocks = store.core_memory_get("t1")
        assert blocks["human"] == "用户偏好中文回复"
        rendered = python_harness.render_core_memory(blocks)
        assert "用户偏好中文回复" in rendered
        assert "Core memory" in rendered
        assert python_harness.render_core_memory({}) == ""
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_derive_history_includes_core_memory():
    history = python_harness.derive_history(
        [{"role": "user", "body": "hi"}], core_memory="Core memory:\n- human: x")
    system = history[0]["content"]
    assert "Core memory" in system
    assert "human: x" in system


def test_derive_history_without_core_memory():
    history = python_harness.derive_history([{"role": "user", "body": "hi"}])
    assert "Core memory" not in history[0]["content"]
