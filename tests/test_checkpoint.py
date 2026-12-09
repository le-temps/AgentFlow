"""Turn checkpoint (LangGraph-Checkpointer-style) tests."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from agentflow import engine

from agentflow.persistence import store

from agentflow.runtime import llm_error, python_harness
from agentflow.runtime.python_harness import ModelReply, Tool, ToolCall, ToolRegistry, run_turn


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
    assert [step for step, _ in checkpoints] == [0, 0, 0, 1]
    # the checkpoint history carries the tool exchange (resumable state)
    roles = [m.get("role") for m in checkpoints[-1][1]]
    assert "tool" in roles


def test_tool_intent_is_checkpointed_before_effect():
    snapshots = []

    def interrupted(_args):
        assert snapshots[-1][1][-1]["role"] == "_pending_tool_calls"
        raise KeyboardInterrupt()

    registry = ToolRegistry()
    registry.register(Tool("write", "Write", {"type": "object", "properties": {}},
                           interrupted))
    gateway = _FakeGateway([ModelReply("", (ToolCall("w1", "write", "{}"),))])
    with pytest.raises(KeyboardInterrupt):
        run_turn([{"role": "user", "body": "go"}], registry, lambda *_a, **_k: None,
                 gateway, checkpoint=lambda step, history: snapshots.append((step, history)))
    assert snapshots[-1][1][-1]["calls"][0]["id"] == "w1"


def test_reconstruct_tool_exchanges_folds_events():
    temp, old = _setup()
    try:
        store.run("UPDATE tasks SET status='completed' WHERE id='t1'")
        store.event("t1", "harness_model_reply", {
            "step": 0, "text": "", "calls": [{"id": "c1", "name": "lookup", "arguments": '{"q":"x"}'}]})
        store.event("t1", "tool_result", {"step": 0, "call_id": "c1", "tool": "lookup",
                                          "result": {"ok": True}})
        history = store.reconstruct_tool_exchanges("t1")
        assert [m["role"] for m in history] == ["assistant", "tool"]
        assert history[0]["tool_calls"][0]["function"]["name"] == "lookup"
        assert history[1]["tool_call_id"] == "c1"
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_run_turn_resumes_from_checkpoint():
    registry = ToolRegistry()
    gateway = _FakeGateway([ModelReply("done")])
    events = []
    resume_history = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    answer = run_turn([], registry, lambda kind, **p: events.append((kind, p)), gateway,
                      resume_from=(1, resume_history))
    assert answer == "done"
    steps = [p for k, p in events if k == "harness_step_started"]
    assert steps[0]["step"] == 2  # resumed at the step after the checkpoint


def test_approval_resume_executes_only_remaining_calls():
    executions = []
    approved = False

    def approve(name, effect, args):
        if not approved:
            raise python_harness.ApprovalPending("approval-1", name, effect, args)
        return True

    registry = ToolRegistry(approve=approve)
    registry.register(Tool("read", "Read", {"type": "object", "properties": {}},
                           lambda _: executions.append("read") or "ok"))
    registry.register(Tool("write", "Write", {"type": "object", "properties": {}},
                           lambda _: executions.append("write") or "ok", effect="write"))
    gateway = _FakeGateway([
        ModelReply("", (ToolCall("r1", "read", "{}"),
                        ToolCall("w1", "write", "{}"),
                        ToolCall("r2", "read", "{}"))),
        ModelReply("done"),
    ])
    checkpoints = []
    with pytest.raises(python_harness.ApprovalPending):
        run_turn([{"role": "user", "body": "go"}], registry, lambda *_a, **_k: None,
                 gateway, checkpoint=lambda step, history: checkpoints.append((step, history)))
    assert executions == ["read"]
    step, history = checkpoints[-1]
    assert [call["id"] for call in history[-1]["calls"]] == ["w1", "r2"]
    approved = True
    answer = run_turn([], registry, lambda *_a, **_k: None, gateway,
                      checkpoint=lambda step, history: checkpoints.append((step, history)),
                      resume_from=(step, history))
    assert answer == "done"
    assert executions == ["read", "write", "read"]


def test_tool_call_limit_stops_extra_calls_before_execution():
    executed = []
    registry = ToolRegistry()
    registry.register(Tool("read", "Read", {"type": "object", "properties": {}},
                           lambda _: executed.append("read") or "ok"))
    gateway = _FakeGateway([ModelReply("", (ToolCall("r1", "read", "{}"),
                                             ToolCall("r2", "read", "{}")))])
    with pytest.raises(RuntimeError, match="tool calls"):
        run_turn([{"role": "user", "body": "go"}], registry, lambda *_a, **_k: None,
                 gateway, max_tool_calls=1)
    assert executed == ["read"]


def test_engine_approval_resume_uses_saved_call_without_new_model_plan():
    temp, old = _setup()
    try:
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES('m1','t1','user','save x')")
        call = {"id": "w1", "name": "storage_set",
                "arguments": '{"key":"review-test","value":"saved"}'}
        approval_id = store.request_approval("t1", "storage_set", "write", call["arguments"])
        store.decide_approval(approval_id, "approved")
        history = [{"role": "system", "content": "test"},
                   {"role": "user", "content": "save x"},
                   {"role": "assistant", "content": None, "tool_calls": [{
                       "id": "w1", "type": "function", "function": {
                           "name": "storage_set", "arguments": call["arguments"]}}]},
                   {"role": "_pending_tool_calls", "calls": [call], "approval_id": approval_id}]
        store.save_turn_checkpoint("t1", 0, history)
        gateway = _FakeGateway([ModelReply("saved")])
        with patch.object(python_harness, "OpenAIModelGateway", return_value=gateway):
            engine._agent_turn("t1", store.task("t1"))
        assert store.storage_get("review-test") == "saved"
        assert store.task("t1")["result"] == "saved"
        assert store.load_turn_checkpoint("t1") is None
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_engine_resume_after_completed_tool_uses_checkpoint_history():
    temp, old = _setup()
    try:
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES('m1','t1','user','continue')")
        history = [{"role": "system", "content": "test"},
                   {"role": "user", "content": "continue"},
                   {"role": "tool", "tool_call_id": "r1", "content": '{"ok":true}'}]
        store.save_turn_checkpoint("t1", 0, history)
        gateway = _FakeGateway([ModelReply("continued")])
        with patch.object(python_harness, "OpenAIModelGateway", return_value=gateway):
            engine._agent_turn("t1", store.task("t1"))
        assert store.task("t1")["result"] == "continued"
        assert store.load_turn_checkpoint("t1") is None
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_engine_does_not_replay_unconfirmed_tool_call():
    temp, old = _setup()
    try:
        store.save_turn_checkpoint("t1", 0, [{"role": "system", "content": "test"},
                                              {"role": "_pending_tool_calls", "calls": [
                                                  {"id": "w1", "name": "storage_set",
                                                   "arguments": '{}'}]}])
        engine._agent_turn("t1", store.task("t1"))
        assert store.task("t1")["status"] == "failed"
        assert store.load_turn_checkpoint("t1") is not None
        assert any(row["kind"] == "effect_unknown" for row in store.rows(
            "SELECT kind FROM events WHERE task_id='t1'"))
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_context_overflow_after_tool_does_not_replay_turn():
    calls = 0

    class OverflowGateway:
        def complete(self, history, tools, on_delta=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                return ModelReply("", (ToolCall("r1", "read", "{}"),))
            raise llm_error.LlmError("context window exceeded", llm_error.CONTEXT_WINDOW_EXCEEDED)

    registry = ToolRegistry()
    registry.register(Tool("read", "Read", {"type": "object", "properties": {}},
                           lambda _: "ok"))
    with pytest.raises(llm_error.LlmError):
        python_harness.run_turn_recovering(
            [{"role": "user", "body": "go"}], registry, lambda *_a, **_k: None,
            gateway=OverflowGateway())
    assert calls == 2
