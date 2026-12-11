"""Structured retrieval-stage tracing.

The engine installs a task-scoped writer; every stage of the hybrid, agentic and
VikingRAG pipelines then reports a structured record without threading a
callback through each call site. Nested retrieval (viking -> knowledge ->
agentic) shares the scope automatically, and each worker thread installs its
own, so traces never leak between concurrent tasks.

Tracing is strictly best-effort: a broken or slow sink must never break the
retrieval path it is observing.
"""

from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import Callable, Iterator

Sink = Callable[[str, dict], None]
Writer = Callable[[str, str, dict], None]
_SINK: contextvars.ContextVar[Sink | None] = contextvars.ContextVar(
    "agentflow_retrieval_sink", default=None
)
_TASK: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "agentflow_retrieval_task", default=None
)
_WRITER: Writer | None = None


def set_event_writer(writer: Writer | None) -> None:
    """Install the durable-event bridge used when no explicit scope is active."""
    global _WRITER
    _WRITER = writer


def emit(stage: str, **payload) -> None:
    """Record one retrieval stage; swallow every sink-side failure."""
    try:
        sink = _SINK.get()
        if sink is not None:
            sink(stage, payload)
            return
        task_id = _TASK.get()
        if task_id and _WRITER is not None:
            _WRITER(task_id, stage, payload)
    except Exception:
        pass


@contextmanager
def scope(sink: Sink) -> Iterator[None]:
    """Install ``sink`` for the duration of one task or tool call."""
    token = _SINK.set(sink)
    try:
        yield
    finally:
        _SINK.reset(token)


def install(sink: Sink):
    """Install a sink for the current thread; pass the token to ``reset``."""
    return _SINK.set(sink)


def reset(token) -> None:
    _SINK.reset(token)


def install_task(task_id: str):
    """Bind trace records to a task for the current thread (one engine turn)."""
    return _TASK.set(task_id)


def reset_task(token) -> None:
    _TASK.reset(token)
