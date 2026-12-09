"""LLM error classification and gateway coding tests."""

import io
import os
import urllib.error
from unittest.mock import patch

from agentflow.runtime import llm_error, python_harness


def test_is_context_window_exceeded():
    # Cases ported from DSH llm/llm/tests/service.spec.ts.
    assert llm_error.is_context_window_exceeded("context_length_exceeded maximum context length")
    assert llm_error.is_context_window_exceeded("This model maximum context length is 128000 tokens")
    assert llm_error.is_context_window_exceeded("input exceeds the model context window limit")
    assert not llm_error.is_context_window_exceeded("context window size must be positive")
    assert not llm_error.is_context_window_exceeded('{"error":{"message":"invalid api key"}}')


def test_is_quota_exceeded():
    assert llm_error.is_quota_exceeded("insufficient_quota")
    assert llm_error.is_quota_exceeded("You exceeded your current quota")
    assert llm_error.is_quota_exceeded("quota exceeded")
    assert not llm_error.is_quota_exceeded("rate limit exceeded, retry later")


def _http_error(body: bytes, code: int = 400) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "http://127.0.0.1", code, "Error", {"content-type": "application/json"}, io.BytesIO(body))


class _FakeStreamResponse:
    def __init__(self, lines):
        self._iter = iter(lines)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._iter)


_CHAT_ENV = {
    "AGENTFLOW_MODEL_API_KEY": "sk-test",
    "AGENTFLOW_MODEL_API_STYLE": "chat_completions",
    "AGENTFLOW_MODEL_BASE_URL": "https://api.example.com/v1",
    "AGENTFLOW_MODEL_NAME": "test-model",
}


def test_gateway_streams_text():
    lines = [
        b'data: {"choices":[{"delta":{"content":"Hello"}}]}',
        b'data: {"choices":[{"delta":{"content":" world"}}]}',
        b'data: [DONE]',
    ]
    deltas = []
    with patch.dict(os.environ, _CHAT_ENV), patch.object(
            python_harness.urllib.request, "urlopen", return_value=_FakeStreamResponse(lines)):
        reply = python_harness.OpenAIModelGateway().complete([], [], on_delta=deltas.append)
    assert "".join(deltas) == "Hello world"
    assert reply.text == "Hello world"
    assert reply.calls == ()


def test_gateway_streams_tool_calls():
    lines = [
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-1","function":{"name":"lookup","arguments":"ab"}}]}}]}',
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"cd"}}]}}]}',
        b'data: [DONE]',
    ]
    with patch.dict(os.environ, _CHAT_ENV), patch.object(
            python_harness.urllib.request, "urlopen", return_value=_FakeStreamResponse(lines)):
        reply = python_harness.OpenAIModelGateway().complete([], [], on_delta=lambda _t: None)
    assert len(reply.calls) == 1
    assert reply.calls[0].name == "lookup"
    assert reply.calls[0].id == "call-1"
    assert reply.calls[0].arguments == "abcd"


def test_classify_http_status():
    assert llm_error.classify_http_status(429) == llm_error.RATE_LIMIT
    assert llm_error.classify_http_status(500) == llm_error.SERVER
    assert llm_error.classify_http_status(408) == llm_error.TIMEOUT
    assert llm_error.classify_http_status(504) == llm_error.TIMEOUT
    assert llm_error.classify_http_status(400) == "HTTP_400"


def test_run_turn_retries_transient_error():
    class RetryGateway:
        def __init__(self):
            self.calls = 0

        def complete(self, history, tools, on_delta=None):
            self.calls += 1
            if self.calls == 1:
                raise llm_error.LlmError("rate limit", llm_error.RATE_LIMIT)
            return python_harness.ModelReply("ok")

    gateway = RetryGateway()
    events = []
    with patch.object(python_harness.time, "sleep", return_value=None):
        answer = python_harness.run_turn([{"role": "user", "body": "hi"}],
                                         python_harness.ToolRegistry(),
                                         lambda kind, **payload: events.append((kind, payload)),
                                         gateway)
    assert answer == "ok"
    assert gateway.calls == 2
    assert any(kind == "harness_retry" for kind, _ in events)


def test_gateway_classifies_context_window_error():
    error = _http_error(b'{"error":{"message":"maximum context length exceeded"}}')
    with patch.dict(os.environ, {
        "AGENTFLOW_MODEL_API_KEY": "sk-test",
        "AGENTFLOW_MODEL_API_STYLE": "chat_completions",
        "AGENTFLOW_MODEL_BASE_URL": "https://api.example.com/v1",
        "AGENTFLOW_MODEL_NAME": "test-model",
    }), patch.object(python_harness.urllib.request, "urlopen", side_effect=error):
        try:
            python_harness.OpenAIModelGateway().complete([], [])
            raised = None
        except llm_error.LlmError as exc:
            raised = exc
    assert raised is not None
    assert raised.code == llm_error.CONTEXT_WINDOW_EXCEEDED


def test_gateway_classifies_quota_error():
    error = _http_error(b'{"error":{"message":"You exceeded your current quota"}}', code=429)
    with patch.dict(os.environ, {
        "AGENTFLOW_MODEL_API_KEY": "sk-test",
        "AGENTFLOW_MODEL_API_STYLE": "chat_completions",
        "AGENTFLOW_MODEL_BASE_URL": "https://api.example.com/v1",
        "AGENTFLOW_MODEL_NAME": "test-model",
    }), patch.object(python_harness.urllib.request, "urlopen", side_effect=error):
        try:
            python_harness.OpenAIModelGateway().complete([], [])
            raised = None
        except llm_error.LlmError as exc:
            raised = exc
    assert raised is not None
    assert raised.code == llm_error.QUOTA
