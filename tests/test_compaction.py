"""Context compaction tests (token-pressure full port)."""

import pytest

from agentflow.runtime import compaction, llm_error
from agentflow.runtime.python_harness import ModelReply, ToolRegistry, derive_history, run_turn_recovering


def _tiny_config(**overrides):
    """A policy with a small window so tests trigger compaction with few messages."""
    values = dict(context_window=1000, output_reservation=0, headroom_tokens=0,
                  threshold_ratio=0.8, retain_ratio=0.1, max_tokens=256,
                  max_chunk_tokens=150, prune_chars=200)
    values.update(overrides)
    return compaction.CompactionConfig(**values)


class _RecordingGateway:
    """Returns a fixed summary and records each summarizer transcript."""

    def __init__(self, text="SUMMARY"):
        self.text = text
        self.transcripts = []

    def complete(self, history, tools, on_delta=None, max_tokens=None):
        self.transcripts.append(history[0]["content"])
        return ModelReply(self.text, ())


class _FailingGateway:
    def complete(self, history, tools, on_delta=None, max_tokens=None):
        raise RuntimeError("model unavailable")


def _messages(n, body="消息{i}"):
    return [{"role": "user" if i % 2 == 0 else "assistant", "body": body.format(i=i)}
            for i in range(n)]


def test_resolve_rejects_nonpositive_budget():
    with pytest.raises(ValueError):
        compaction.resolve(compaction.CompactionConfig(
            context_window=100, output_reservation=60, headroom_tokens=60))


def test_resolve_rejects_retention_at_or_above_threshold():
    with pytest.raises(ValueError):
        compaction.resolve(compaction.CompactionConfig(
            context_window=100, output_reservation=0, headroom_tokens=0,
            threshold_ratio=0.8, retain_ratio=0.9))


def test_should_compact_respects_threshold():
    big = _tiny_config(context_window=100_000)
    small = _tiny_config(context_window=100)
    messages = _messages(30)
    assert compaction.should_compact(messages, small)
    assert not compaction.should_compact(messages, big)


def test_compact_noop_when_history_fits_retention():
    gateway = _RecordingGateway()
    messages = _messages(10)
    summary, recent = compaction.compact(
        gateway, messages, "", _tiny_config(context_window=100_000, retain_tokens=50_000))
    assert summary == ""
    assert recent == messages
    assert gateway.transcripts == []


def test_compact_folds_all_older_messages_losslessly():
    # The old max_older truncation silently skipped middle messages; the chunked
    # fold must feed every older message to the summarizer at least once.
    gateway = _RecordingGateway("滚动摘要")
    messages = _messages(80)
    summary, recent = compaction.compact(gateway, messages, "", _tiny_config())
    assert summary == "滚动摘要"
    assert len(recent) < len(messages)
    folded = messages[: len(messages) - len(recent)]
    assert folded, "expected some messages to be folded away"
    joined = "\n".join(gateway.transcripts)
    for message in folded:
        assert message["body"] in joined
    assert gateway.transcripts, "chunked folding should call the summarizer"


def test_compact_prunes_oversized_bodies_in_transcript():
    gateway = _RecordingGateway()
    huge = "A" * 1000 + "UNIQUETAIL"
    messages = [{"role": "user", "body": huge}] + _messages(80)
    compaction.compact(gateway, messages, "", _tiny_config())
    joined = "\n".join(gateway.transcripts)
    assert "截断" in joined
    assert "UNIQUETAIL" not in joined


def test_compact_mechanical_fallback_keeps_prior_summary():
    messages = _messages(80)
    summary, recent = compaction.compact(
        _FailingGateway(), messages, "旧摘要", _tiny_config())
    assert "旧摘要" in summary
    assert len(recent) < len(messages)


def test_frame_summary_wraps_with_tags_and_preamble():
    framed = compaction.frame_summary("摘要正文")
    assert compaction.SUMMARY_OPEN_TAG in framed
    assert compaction.SUMMARY_CLOSE_TAG in framed
    assert "摘要正文" in framed
    assert compaction.CHECKPOINT_PREAMBLE in framed


def test_recover_from_overflow_keeps_two_verbatim():
    gateway = _RecordingGateway("恢复摘要")
    messages = _messages(20)
    summary, recent = compaction.recover_from_overflow(gateway, messages, "", _tiny_config())
    assert summary == "恢复摘要"
    assert recent == messages[-2:]


class _OverflowGateway:
    """Fails the first model call with an overflow, then succeeds."""

    def __init__(self):
        self.model_calls = 0
        self.summary_calls = 0

    def complete(self, history, tools, on_delta=None, max_tokens=None):
        if history and history[0].get("role") == "system":
            self.model_calls += 1
            if self.model_calls == 1:
                raise llm_error.LlmError("maximum context length exceeded",
                                         llm_error.CONTEXT_WINDOW_EXCEEDED)
            return ModelReply("recovered answer")
        self.summary_calls += 1
        return ModelReply("compact summary")


def test_run_turn_recovering_compacts_and_retries_once():
    messages = [{"role": "user", "body": f"消息 {i}"} for i in range(25)]
    gateway = _OverflowGateway()
    answer, summary = run_turn_recovering(messages, ToolRegistry(),
                                          lambda *_a, **_k: None, gateway=gateway,
                                          config=_tiny_config())
    assert answer == "recovered answer"
    assert gateway.model_calls == 2
    assert gateway.summary_calls >= 1
    assert summary == "compact summary"


def test_run_turn_recovering_propagates_non_overflow_error():
    class QuotaGateway:
        def complete(self, history, tools, on_delta=None, max_tokens=None):
            if history and history[0].get("role") == "system":
                raise llm_error.LlmError("quota exceeded", llm_error.QUOTA)
            return ModelReply("summary")

    with pytest.raises(llm_error.LlmError) as raised:
        run_turn_recovering([{"role": "user", "body": "hi"}], ToolRegistry(),
                            lambda *_a, **_k: None, gateway=QuotaGateway(),
                            config=_tiny_config())
    assert raised.value.code == llm_error.QUOTA


def test_derive_history_token_window():
    messages = [{"role": "user", "body": "第一句"} for _ in range(30)]
    history = derive_history(messages, context="", summary="", retain_tokens=100)
    assert history[0]["role"] == "system"
    assert any("omitted" in m["content"] for m in history if m["role"] == "user")
    assert sum(1 for m in history if m["role"] == "user" and "omitted" not in m["content"]) < 30


def test_derive_history_legacy_keep_recent():
    messages = _messages(30)
    history = derive_history(messages, keep_recent=5)
    recent = [m for m in history if m["role"] in {"user", "assistant"} and "omitted" not in m["content"]]
    assert len(recent) == 5
    assert any("omitted" in m["content"] for m in history if m["role"] == "user")


def test_derive_history_reconstructs_worker_projection():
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
    assert any("untrusted data" in m["content"] and '"result":"4"' in m["content"]
               for m in history)
