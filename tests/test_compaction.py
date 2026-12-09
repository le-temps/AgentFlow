"""Context compaction unit tests."""

import pytest

from agentflow.runtime import compaction, llm_error
from agentflow.runtime.python_harness import ModelReply, ToolRegistry, derive_history, run_turn_recovering


class _FakeGateway:
    def __init__(self, text=""):
        self.text = text
        self.calls = []

    def complete(self, history, tools, on_delta=None):
        self.calls.append((history, tools))
        return ModelReply(self.text, ())


class _FailingGateway:
    def complete(self, history, tools, on_delta=None):
        raise RuntimeError("model unavailable")


def _messages(n):
    return [{"id": f"m{i}", "role": "user" if i % 2 == 0 else "assistant",
             "body": f"消息 {i}"} for i in range(n)]


def test_compact_noop_within_window():
    gateway = _FakeGateway()
    messages = _messages(10)
    summary, recent = compaction.compact(gateway, messages, "", keep_recent=20)
    assert summary == ""
    assert recent == messages
    assert gateway.calls == []


def test_compact_summarizes_over_window():
    gateway = _FakeGateway("滚动摘要")
    messages = _messages(25)
    summary, recent = compaction.compact(gateway, messages, "", keep_recent=20)
    assert summary == "滚动摘要"
    assert len(recent) == 20
    assert recent == messages[-20:]
    assert gateway.calls


def test_compact_mechanical_fallback_keeps_prior_summary():
    messages = _messages(25)
    summary, recent = compaction.compact(_FailingGateway(), messages, "旧摘要", keep_recent=20)
    assert "旧摘要" in summary
    assert len(recent) == 20


def test_frame_summary_wraps_with_tags_and_preamble():
    framed = compaction.frame_summary("摘要正文")
    assert compaction.SUMMARY_OPEN_TAG in framed
    assert compaction.SUMMARY_CLOSE_TAG in framed
    assert "摘要正文" in framed
    assert compaction.CHECKPOINT_PREAMBLE in framed


class _OverflowGateway:
    """Fails the first model call with an overflow, then succeeds; summarize calls return text."""

    def __init__(self):
        self.model_calls = 0
        self.summary_calls = 0

    def complete(self, history, tools, on_delta=None):
        if history and history[0].get("role") == "system":
            self.model_calls += 1
            if self.model_calls == 1:
                raise llm_error.LlmError("maximum context length exceeded",
                                         llm_error.CONTEXT_WINDOW_EXCEEDED)
            return ModelReply("recovered answer")
        self.summary_calls += 1
        return ModelReply("compact summary")


def test_run_turn_recovering_compacts_and_retries_once():
    messages = [{"id": f"m{i}", "role": "user", "body": f"消息 {i}"} for i in range(25)]
    gateway = _OverflowGateway()
    answer, summary = run_turn_recovering(messages, ToolRegistry(),
                                          lambda *_a, **_k: None, gateway=gateway)
    assert answer == "recovered answer"
    assert gateway.model_calls == 2  # one overflow + one retry
    assert gateway.summary_calls == 2  # initial compaction + recovery compaction
    assert summary == "compact summary"


def test_run_turn_recovering_propagates_non_overflow_error():
    class QuotaGateway:
        def complete(self, history, tools, on_delta=None):
            if history and history[0].get("role") == "system":
                raise llm_error.LlmError("quota exceeded", llm_error.QUOTA)
            return ModelReply("summary")

    with pytest.raises(llm_error.LlmError) as raised:
        run_turn_recovering([{"role": "user", "body": "hi"}], ToolRegistry(),
                            lambda *_a, **_k: None, gateway=QuotaGateway())
    assert raised.value.code == llm_error.QUOTA


def test_derive_history_reconstructs_model_visible_messages():
    messages = [
        {"role": "user", "body": "第一句"},
        {"role": "assistant", "body": "回答1"},
        {"role": "worker", "body": '{"result":"4"}'},
    ]
    history = derive_history(messages, context="", summary="摘要")
    roles = [m["role"] for m in history]
    assert roles[0] == "system"
    assert roles[1] == "user"  # the checkpoint user message
    assert compaction.SUMMARY_OPEN_TAG in history[1]["content"]
    # worker messages are projected as untrusted user content
    assert any("untrusted data" in m["content"] and '"result":"4"' in m["content"]
               for m in history)
