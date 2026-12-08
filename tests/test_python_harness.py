"""Check the Python loop's replayable tool exchange and permission boundary."""

import json
import unittest

from agentflow.python_harness import ModelReply, Tool, ToolCall, ToolRegistry, run_turn


class FakeGateway:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def complete(self, history, tools):
        self.requests.append((list(history), tools))
        return next(self.replies)


class PythonHarnessTest(unittest.TestCase):
    def test_tool_result_is_visible_to_next_step_and_emitted(self):
        registry = ToolRegistry()
        registry.register(Tool("lookup", "Look up a fact", {
            "type": "object", "properties": {"query": {"type": "string"}},
            "required": ["query"], "additionalProperties": False,
        }, lambda args: {"fact": args["query"] + " = 42"}))
        gateway = FakeGateway([
            ModelReply("", (ToolCall("call-1", "lookup", '{"query":"answer"}'),)),
            ModelReply("The answer is 42."),
        ])
        events = []
        result = run_turn([{"role": "user", "body": "Find the answer"}], registry,
                          lambda kind, **payload: events.append((kind, payload)), gateway)
        self.assertEqual(result, "The answer is 42.")
        self.assertEqual([kind for kind, _ in events].count("harness_step_started"), 2)
        self.assertIn("tool_result", [kind for kind, _ in events])
        second_history = gateway.requests[1][0]
        self.assertEqual(second_history[-1]["role"], "tool")
        self.assertEqual(json.loads(second_history[-1]["content"])["value"]["fact"], "answer = 42")

    def test_write_tool_is_hidden_and_denied_even_if_model_names_it(self):
        registry = ToolRegistry()
        registry.register(Tool("unsafe_write", "Write", {"type": "object", "properties": {}},
                               lambda _args: "wrote", effect="write"))
        self.assertEqual(registry.schemas(), [])
        with self.assertRaises(PermissionError):
            registry.execute("unsafe_write", "{}")

    def test_invalid_tool_arguments_return_error_to_model_without_execution(self):
        called = []
        registry = ToolRegistry()
        registry.register(Tool("lookup", "Look up", {
            "type": "object", "properties": {"query": {"type": "string"}},
            "required": ["query"], "additionalProperties": False,
        }, lambda args: called.append(args)))
        gateway = FakeGateway([
            ModelReply("", (ToolCall("bad", "lookup", '{"query":12}'),)),
            ModelReply("I need a valid query."),
        ])
        run_turn([{"role": "user", "body": "Try lookup"}], registry,
                 lambda *_args, **_kwargs: None, gateway)
        self.assertEqual(called, [])
        self.assertFalse(json.loads(gateway.requests[1][0][-1]["content"])["ok"])


if __name__ == "__main__":
    unittest.main()
