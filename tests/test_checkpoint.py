"""Turn checkpoint (LangGraph-Checkpointer-style) tests."""

import tempfile
from pathlib import Path

from agentflow import python_harness, store
from agentflow.python_harness import ModelReply, Tool, ToolCall, ToolRegistry, run_turn


def _setup():
    temp = tempfile.TemporaryDirectory()
    old = store.DB_PATH
    store.DB_PATH = Path(temp.name) / "checkpoint.sqlite3"
    store.init()
    store.run("INSERT INTO tasks(id,goal,status) VALUES('t1','g','running')")
    return temp, old


def test_checkpoint_save_load_clear():
    temp, old = _setup()
    try:
        store.save_turn_checkpoint("t1", 2, [{"role": "user", "content": "hi"}])
        loaded = store.load_turn_checkpoint("t1")
        assert loaded["step"] == 2
        assert loaded["history"] == [{"role": "user", "content": "hi"}]
        store.save_turn_checkpoint("t1", 3, [{"role": "user", "content": "hi"}])
        assert store.load_turn_checkpoint("t1")["step"] == 3
        store.clear_turn_checkpoint("t1")
        assert store.load_turn_checkpoint("t1") is None
    finally:
        store.DB_PATH = old
        temp.cleanup()


class _FakeGateway:
    def __init__(self, replies):
        self.replies = iter(replies)

    def complete(self, history, tools, on_delta=None):
        return next(self.replies)


def test_run_turn_invokes_checkpoint_each_step():
    registry = ToolRegistry()
    registry.register(Tool("lookup", "Look up", {
        "type": "object", "properties": {"q": {"type": "string"}},
        "required": ["q"], "additionalProperties": False,
    }, lambda args: {"ok": True}))
    gateway = _FakeGateway([
        ModelReply("", (ToolCall("c1", "lookup", '{"q":"x"}'),)),
        ModelReply("done"),
    ])
    checkpoints = []
    answer = run_turn([{"role": "user", "body": "hi"}], registry,
                      lambda *_a, **_k: None, gateway,
                      checkpoint=lambda step, history: checkpoints.append((step, history)))
    assert answer == "done"
    assert [step for step, _ in checkpoints] == [0, 1]
    # the checkpoint history carries the tool exchange (resumable state)
    roles = [m.get("role") for m in checkpoints[-1][1]]
    assert "tool" in roles
