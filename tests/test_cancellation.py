# -*- coding: utf-8 -*-
import unittest

from agentflow.infra.cancellation import CancellationToken, TurnCancelled
from agentflow.runtime import python_harness


class CancellationTokenTest(unittest.TestCase):
    def test_not_cancelled_does_not_raise(self):
        token = CancellationToken()
        self.assertFalse(token.cancelled)
        token.check()  # no raise

    def test_check_raises_after_cancel(self):
        token = CancellationToken()
        token.cancel("user stop")
        self.assertTrue(token.cancelled)
        with self.assertRaises(TurnCancelled) as ctx:
            token.check()
        self.assertEqual(ctx.exception.reason, "user stop")

    def test_first_reason_wins(self):
        token = CancellationToken()
        token.cancel("first")
        token.cancel("second")
        self.assertEqual(token.reason, "first")


class StreamAbortTest(unittest.TestCase):
    def test_stream_checks_token_between_chunks(self):
        token = CancellationToken()

        class FakeResponse:
            def __iter__(self):
                yield b'data: {"choices":[{"delta":{"content":"a"}}]}\n'
                token.cancel("user stop")
                yield b'data: {"choices":[{"delta":{"content":"b"}}]}\n'

        deltas = []
        with self.assertRaises(TurnCancelled) as ctx:
            python_harness.OpenAIModelGateway._complete_stream(
                "chat_completions", FakeResponse(), deltas.append, cancel_token=token)
        self.assertEqual(ctx.exception.reason, "user stop")
        # The first chunk is emitted before the cancellation is observed.
        self.assertEqual(deltas, ["a"])


class RunTurnCancelTest(unittest.TestCase):
    def test_pre_cancelled_token_raises_at_boundary(self):
        token = CancellationToken()
        token.cancel("stop")
        registry = python_harness.ToolRegistry()
        with self.assertRaises(TurnCancelled):
            python_harness.run_turn(
                [{"role": "user", "body": "hello"}], registry,
                lambda *args, **kwargs: None, cancel_token=token, max_steps=1)


if __name__ == "__main__":
    unittest.main()
