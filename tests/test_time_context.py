from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from agentflow.infra import time_context
from agentflow.runtime.python_harness import ModelReply, Tool, ToolCall, ToolRegistry, run_turn


def test_clock_uses_local_date_and_weekday_across_utc_midnight(monkeypatch):
    monkeypatch.setenv("AGENTFLOW_TIMEZONE", "Asia/Shanghai")
    reading = time_context.sample(datetime(2026, 12, 7, 17, tzinfo=timezone.utc))
    assert reading["date"] == "2026-12-08"
    assert reading["weekday"] == "Tuesday"
    assert "星期二" in reading["text"]
    monkeypatch.setenv("AGENTFLOW_TIMEZONE", "America/Los_Angeles")
    assert time_context.sample(datetime(2026, 12, 7, 17, tzinfo=timezone.utc))["date"] == "2026-12-07"
    with pytest.raises(ValueError):
        time_context.sample(datetime(2026, 12, 8))


@pytest.mark.parametrize("minutes, expected", [(1, 1), (11, 2)])
def test_loop_appends_and_records_clock_refresh(minutes, expected, monkeypatch):
    monkeypatch.setenv("AGENTFLOW_TIMEZONE", "Asia/Shanghai")
    readings = [time_context.sample(datetime(2026, 12, 8, 0, minute, tzinfo=timezone.utc))
                for minute in (0, minutes)]
    requests, events = [], []
    class Gateway:
        def complete(self, history, tools, on_delta=None):
            requests.append(list(history))
            if len(requests) == 1:
                return ModelReply("", (ToolCall("one", "lookup", "{}"),))
            return ModelReply("星期二")
    registry = ToolRegistry()
    registry.register(Tool("lookup", "Lookup", {"type": "object"}, lambda args: "OK"))
    with patch.object(time_context, "sample", side_effect=readings):
        assert run_turn([{"role": "user", "body": "今天星期几"}], registry,
                        lambda kind, **data: events.append((kind, data)), Gateway()) == "星期二"
    assert sum(kind == "time_context" for kind, _ in events) == expected
    assert "星期二" in requests[0][-1]["content"]
    assert requests[0][0] == requests[1][0]
    assert any(message["role"] == "tool" for message in requests[1])
