"""The personal assistant delegates ordinary turns and keeps document work separate."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine, harness, knowledge, store


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "agentflow.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.original
        self.temp.cleanup()

    def test_greeting_uses_personal_agent_without_plan_or_search(self):
        def answer(messages, registry, emit, **kwargs):
            self.assertEqual(messages[-1]["body"], "你好")
            self.assertIn("delegate_agent", [tool["name"] for tool in registry.schemas()])
            self.assertIn("agentflow-knowledge", kwargs["context"])
            emit("harness_step_started", step=0)
            return "你好！有什么需要我帮忙的？"

        with patch.object(engine.python_harness, "run_turn", side_effect=answer), patch.object(
                engine, "launch", side_effect=engine._work):
            task_id = engine.create("你好", mode="auto")
        item = store.task(task_id)
        self.assertEqual(item["status"], "completed")
        self.assertEqual(item["route"], "agent")
        self.assertEqual(item["plan"], [])
        self.assertEqual([m["role"] for m in item["messages"]], ["user", "assistant"])
        self.assertNotIn("知识库中没有足够证据", item["result"])
        kinds = [event["kind"] for event in store.rows("SELECT kind FROM events WHERE task_id=?", (task_id,))]
        self.assertIn("route_selected", kinds)
        self.assertIn("harness_step_started", kinds)
        self.assertNotIn("worker_dispatched", kinds)

    def test_follow_up_uses_prior_turns_and_can_change_route(self):
        calls = []
        def answer(messages, _registry, _emit, **_kwargs):
            calls.append([message["body"] for message in messages])
            reply = "我叫 AgentFlow。" if len(calls) == 1 else "我刚才说我叫 AgentFlow。"
            return reply

        with patch.object(engine.python_harness, "run_turn", side_effect=answer), patch.object(
                engine, "model", return_value=json.dumps({"route": "agent", "reason": "普通追问"})), patch.object(
                engine, "launch", side_effect=engine._work):
            task_id = engine.create("你好", mode="auto")
            store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
                      (store.new_id(), task_id, "你刚才说你叫什么？"))
            store.run("UPDATE tasks SET goal=?,result='' WHERE id=?", ("你刚才说你叫什么？", task_id))
            engine.resume(task_id)
        item = store.task(task_id)
        self.assertEqual([m["role"] for m in item["messages"]],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual(calls, [["你好"], ["你好", "我叫 AgentFlow。", "你刚才说你叫什么？"]])
        self.assertEqual(item["result"], "我刚才说我叫 AgentFlow。")

    def test_document_request_dispatches_knowledge_worker(self):
        knowledge.add_document(None, "facts.txt", b"Budget is 100 yuan")
        answers = iter([json.dumps({"route": "knowledge", "reason": "需要上传资料"}),
                        json.dumps(["Find Budget"]), "100 yuan [facts.txt, text, char 1]",
                        json.dumps({"approved": True, "reason": "supported", "revision": "",
                                    "follow_up_query": ""})])
        with patch.object(engine, "model", side_effect=lambda _prompt, **_kwargs: next(answers)), patch.object(
                engine, "launch", side_effect=engine._work):
            task_id = engine.create("根据上传的 facts.txt，预算是多少？", mode="auto")
        item = store.task(task_id)
        self.assertEqual(item["route"], "knowledge")
        self.assertIn("100 yuan", item["result"])
        self.assertTrue(store.rows("SELECT id FROM events WHERE task_id=? AND kind='worker_dispatched'",
                                   (task_id,)))

    def test_router_failure_defaults_to_agent_without_claiming_knowledge(self):
        self.assertEqual(harness.decide("auto", [{"role": "user", "body": "你好"}],
                                        lambda _: (_ for _ in ()).throw(RuntimeError())).route, "agent")
        self.assertEqual(harness.decide("auto", [{"role": "user", "body": "根据上传的文件总结"}],
                                        lambda _: (_ for _ in ()).throw(RuntimeError())).route, "knowledge")

    def test_personal_agent_can_start_and_read_background_worker(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('parent','test','completed')")
        with patch.object(engine, "model", return_value="4"):
            tools = engine._personal_tools("parent", "public")
            job_id = tools.execute("start_agent", json.dumps({"agent": "general", "task": "2+2"}))["job_id"]
            for _ in range(100):
                state = tools.execute("get_agent", json.dumps({"job_id": job_id}))
                if state["status"] == "completed":
                    break
                time.sleep(0.02)
        self.assertEqual(state["result"], "4")
        self.assertTrue(store.rows("SELECT id FROM events WHERE task_id='parent' AND kind='worker_completed'"))

if __name__ == "__main__":
    unittest.main()
