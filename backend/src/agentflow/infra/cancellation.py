"""Cooperative cancellation — the Python equivalent of DSH's AbortSignal.

A ``CancellationToken`` propagates a user stop through the model gateway and the
agent loop. The gateway checks it between streamed chunks, and the loop checks it
at step and tool boundaries, so a running turn settles as ``TurnCancelled`` at the
next safe point instead of being force-killed. Mirrors DSH ``session.ts``: cancel
aborts admission and the in-flight request, then the turn drains to quiescence.
"""

from __future__ import annotations

import threading


class TurnCancelled(Exception):
    """A user stopped the current turn (DSH's ``aborted`` turn reason)."""

    def __init__(self, reason: str = "Turn cancelled"):
        super().__init__(reason)
        self.reason = reason


class CancellationToken:
    """A thread-safe, one-shot cancellation signal."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason: str | None = None

    def cancel(self, reason: str = "Turn cancelled") -> None:
        """Signal cancellation once; the first reason wins."""
        if self.reason is None:
            self.reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        """Raise ``TurnCancelled`` when cancellation has been signalled."""
        if self._event.is_set():
            raise TurnCancelled(self.reason or "Turn cancelled")
