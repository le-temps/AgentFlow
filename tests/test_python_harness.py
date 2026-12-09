"""Check the Python loop's replayable tool exchange and permission boundary."""

import json
import unittest

from agentflow.runtime.python_harness import ModelReply, Tool, ToolCall, ToolOutputError, ToolRegistry, run_turn


class FakeGateway:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def complete(self, history, tools, on_delta=None):
        self.requests.append((list(history), tools))
        return next(self.replies)


class PythonHarnessTest(unittest.TestCase):
    def test_background_worker_result_reaches_model_as_untrusted_data(self):
        gateway = FakeGateway([ModelReply("已收到结果。")])
        run_turn([{"role": "user", "body": "计算一下"},
                  {"role": "worker", "body": '{"job_id":"j1","result":"4"}'}],
                 ToolRegistry(), lambda *_args, **_kwargs: None, gateway)
        history = gateway.requests[0][0]
        self.assertTrue(any("untrusted data" in message.get("content", "")
                            and '"result":"4"' in message["content"]
                            for message in history))

    def test_long_conversation_advertises_searchable_older_messages(self):
        gateway = FakeGateway([ModelReply("继续。")])
        messages = [{"role": "user", "body": f"消息 {index}"} for index in range(25)]
        run_turn(messages, ToolRegistry(), lambda *_args, **_kwargs: None, gateway)
        history = gateway.requests[0][0]
        self.assertTrue(any("5 older saved messages" in message.get("content", "")
                            for message in history))
        self.assertFalse(any(message.get("content") == "消息 0" for message in history))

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

    def test_write_tool_is_advertised_when_approval_guard_is_present(self):
        decisions = []
        registry = ToolRegistry(approve=lambda name, effect, args:
                                decisions.append((name, effect, args)) or False)
        registry.register(Tool("write_file", "Write", {"type": "object", "properties": {}},
                               lambda _args: "wrote", effect="write"))
        self.assertEqual([tool["name"] for tool in registry.schemas()], ["write_file"])
        with self.assertRaises(PermissionError):
            registry.execute("write_file", "{}")
        self.assertEqual(decisions, [("write_file", "write", {})])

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

    def test_tool_output_schema_validates_and_errors_invalid(self):
        output_schema = {
            "type": "object",
            "properties": {"fact": {"type": "string"}},
            "required": ["fact"], "additionalProperties": False,
        }
        registry = ToolRegistry()
        registry.register(Tool("lookup", "Look up a fact", {
            "type": "object", "properties": {"query": {"type": "string"}},
            "required": ["query"], "additionalProperties": False,
        }, lambda args: {"fact": args["query"]}, output=output_schema))
        # Valid output passes.
        self.assertEqual(registry.execute("lookup", '{"query":"x"}')["fact"], "x")
        # Invalid output (missing required field, wrong type) fails as ToolOutputError.
        registry.register(Tool("bad", "Returns wrong shape", {
            "type": "object", "properties": {}, "additionalProperties": False,
        }, lambda _args: {"nope": 1}, output=output_schema))
        with self.assertRaises(ToolOutputError) as raised:
            registry.execute("bad", "{}")
        self.assertEqual(raised.exception.code, "INVALID_TOOL_OUTPUT")

    def test_tool_output_error_reaches_model(self):
        registry = ToolRegistry()
        registry.register(Tool("lookup", "Look up", {
            "type": "object", "properties": {"query": {"type": "string"}},
            "required": ["query"], "additionalProperties": False,
        }, lambda args: {"wrong": 1}, output={
            "type": "object", "properties": {"fact": {"type": "string"}},
            "required": ["fact"], "additionalProperties": False,
        }))
        gateway = FakeGateway([
            ModelReply("", (ToolCall("call-1", "lookup", '{"query":"x"}'),)),
            ModelReply("I could not retrieve it."),
        ])
        run_turn([{"role": "user", "body": "Find it"}], registry,
                 lambda *_args, **_kwargs: None, gateway)
        tool_content = json.loads(gateway.requests[1][0][-1]["content"])
        self.assertFalse(tool_content["ok"])
        self.assertEqual(tool_content["error"]["code"], "INVALID_TOOL_OUTPUT")

    def test_repeat_tool_reminder_breaks_loop(self):
        registry = ToolRegistry()
        registry.register(Tool("lookup", "Look up", {
            "type": "object", "properties": {"q": {"type": "string"}},
            "required": ["q"], "additionalProperties": False,
        }, lambda args: {"ok": True}))
        gateway = FakeGateway([
            ModelReply("", (ToolCall("c1", "lookup", '{"q":"x"}'),)),
            ModelReply("", (ToolCall("c2", "lookup", '{"q":"x"}'),)),
            ModelReply("", (ToolCall("c3", "lookup", '{"q":"x"}'),)),
            ModelReply("I will try differently."),
        ])
        events = []
        run_turn([{"role": "user", "body": "hi"}], registry,
                 lambda kind, **payload: events.append((kind, payload)), gateway)
        reminders = [payload for kind, payload in events if kind == "repeat_reminder"]
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]["count"], 3)
        last_history = gateway.requests[-1][0]
        self.assertTrue(any("repeating the exact same tool call" in (message.get("content") or "")
                            for message in last_history))


if __name__ == "__main__":
    unittest.main()
