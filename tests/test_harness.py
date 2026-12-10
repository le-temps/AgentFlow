"""The personal assistant delegates ordinary turns and keeps document work separate."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine

from agentflow.persistence import store

from agentflow.retrieval import knowledge

from agentflow.runtime import harness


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
        answers = iter([json.dumps(["Find Budget"]), "100 yuan [facts.txt, text, char 1]",
                        json.dumps({"approved": True, "reason": "supported", "revision": "",
                                    "follow_up_query": ""})])
        with patch.object(engine, "model", side_effect=lambda _prompt, **_kwargs: next(answers)), patch.object(
                engine, "launch", side_effect=engine._work):
            task_id = engine.create("根据上传的 facts.txt，预算是多少？", mode="task")
        item = store.task(task_id)
        self.assertEqual(item["route"], "knowledge")
        self.assertIn("100 yuan", item["result"])
        self.assertTrue(store.rows("SELECT id FROM events WHERE task_id=? AND kind='worker_dispatched'",
                                   (task_id,)))

    def test_auto_routes_to_personal_agent_and_task_to_knowledge(self):
        # auto no longer does a model round-trip to pick agent vs knowledge: it
        # always hands the turn to the personal agent, which invokes the
        # rag/grep/knowledge sub-agents as needed.
        throwing = lambda _: (_ for _ in ()).throw(RuntimeError())
        self.assertEqual(harness.decide("auto", [{"role": "user", "body": "你好"}], throwing).route, "agent")
        self.assertEqual(harness.decide("auto", [{"role": "user", "body": "根据上传的文件总结"}], throwing).route, "agent")
        self.assertEqual(harness.decide("task", [{"role": "user", "body": "总结"}], throwing).route, "knowledge")
        self.assertEqual(harness.decide("chat", [{"role": "user", "body": "闲聊"}], throwing).route, "chat")
        self.assertEqual(harness.decide("agent", [{"role": "user", "body": "写代码"}], throwing).route, "agent")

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
        for _ in range(100):
            if store.rows("SELECT id FROM events WHERE task_id='parent' AND kind='worker_settled'"):
                break
            time.sleep(0.02)
        self.assertTrue(store.rows("SELECT id FROM events WHERE task_id='parent' AND kind='worker_completed'"))
        for _ in range(100):
            if store.rows("SELECT id FROM events WHERE task_id='parent' AND kind='worker_settled'"):
                break
            time.sleep(0.02)
        self.assertTrue(store.rows("SELECT id FROM events WHERE task_id='parent' AND kind='worker_settled'"))

    def test_personal_agent_can_recall_old_messages_by_id(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('history','first','completed')")
        store.run("INSERT INTO tasks(id,goal,status) VALUES('other','secret','completed')")
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES('first','history','user',?)",
                  ("预算是 42%_ 元",))
        for index in range(25):
            store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,?,?)",
                      (f"later-{index}", "history", "assistant", f"后续消息 {index}"))
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES('secret','other','user','预算是 99%_ 元')")
        tools = engine._personal_tools("history", "public")
        hits = tools.execute("search_messages", json.dumps({"query": "42%_"}))
        self.assertEqual([hit["id"] for hit in hits], ["first"])
        self.assertEqual(tools.execute("read_message_context", json.dumps({"message_id": "first", "after": 1}))[1]["id"],
                         "later-0")
        with self.assertRaises(ValueError):
            tools.execute("read_message_context", json.dumps({"message_id": "secret"}))

    def test_todo_write_replaces_list_and_validates(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('todo-task','goal','completed')")
        tools = engine._personal_tools("todo-task", "public")
        result = tools.execute("todo_write", json.dumps({"todos": [
            {"content": "第一步", "status": "in_progress"},
            {"content": "第二步", "status": "pending"},
        ]}))
        self.assertEqual(result["counts"], {"pending": 1, "inProgress": 1, "completed": 0})
        persisted = json.loads(store.one("SELECT todos FROM tasks WHERE id='todo-task'")["todos"])
        self.assertEqual(persisted, [{"content": "第一步", "status": "in_progress"},
                                     {"content": "第二步", "status": "pending"}])
        with self.assertRaises(ValueError):
            tools.execute("todo_write", json.dumps({"todos": [
                {"content": "a", "status": "pending"}, {"content": "a", "status": "pending"}]}))
        with self.assertRaises(ValueError):
            tools.execute("todo_write", json.dumps({"todos": [
                {"content": "a", "status": "in_progress"}, {"content": "b", "status": "in_progress"}]}))

    def test_ask_user_question_waits_for_answer(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('ask-task','goal','completed')")
        tools = engine._personal_tools("ask-task", "public")
        result_holder = []

        def run():
            result_holder.append(tools.execute("ask_user_question", json.dumps({"questions": [
                {"id": "q1", "question": "确认一下？", "options": [{"label": "是"}, {"label": "否"}]}
            ]})))

        thread = threading.Thread(target=run)
        thread.start()
        for _ in range(200):
            row = store.one("SELECT id FROM user_questions WHERE task_id='ask-task'")
            if row:
                break
            time.sleep(0.01)
        question_id = store.one("SELECT id FROM user_questions WHERE task_id='ask-task'")["id"]
        store.submit_user_answers(question_id, [{"id": "q1", "selected": ["是"]}])
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result_holder[0]["answers"], [{"id": "q1", "selected": ["是"]}])

    def test_feedback_is_recorded_and_readable(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('fb-task','goal','completed')")
        store.record_feedback("fb-task", rating="positive", comment="很好")
        store.record_feedback("fb-task", rating="negative", comment="引用不准确")
        self.assertEqual(len(store.list_feedback("fb-task")), 2)
        tools = engine._personal_tools("fb-task", "public")
        listed = tools.execute("list_feedback", "{}")
        self.assertEqual([item["rating"] for item in listed], ["positive", "negative"])

    def test_search_messages_tokenized_fallback(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('tk-task','g','completed')")
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES('m1','tk-task','user','预算是 42 元')")
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES('m2','tk-task','user','天气很好')")
        tools = engine._personal_tools("tk-task", "public")
        hits = tools.execute("search_messages", json.dumps({"query": "预算多少"}))
        self.assertEqual([hit["id"] for hit in hits], ["m1"])

    def test_storage_kv_roundtrip(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('st-task','g','completed')")
        store.storage_set("k1", {"a": 1})
        store.storage_set("k2", "hello")
        store.storage_set("k1", {"a": 2})  # upsert
        self.assertEqual(store.storage_get("k1"), {"a": 2})
        self.assertEqual(store.storage_get("k2"), "hello")
        self.assertIsNone(store.storage_get("missing"))
        self.assertEqual(store.storage_list(), ["k1", "k2"])
        tools = engine._personal_tools("st-task", "public")
        self.assertEqual(tools.execute("storage_get", json.dumps({"key": "k2"})), "hello")

    def test_deliverable_recorded_and_listed(self):
        store.run("INSERT INTO tasks(id,goal,status,permission_mode) "
                  "VALUES('dl-task','g','completed','full')")
        store.add_deliverable("dl-task", "out/report.docx")
        store.add_deliverable("dl-task", "out/data.csv")
        self.assertEqual(len(store.list_deliverables("dl-task")), 2)
        tools = engine._personal_tools("dl-task", "public")
        delivered = tools.execute("deliver_file", json.dumps({"path": "out/final.docx"}))
        self.assertEqual(delivered["path"], "out/final.docx")
        self.assertEqual(len(store.list_deliverables("dl-task")), 3)

    def test_settings_and_credentials(self):
        store.run("INSERT INTO tasks(id,goal,status) VALUES('cfg-task','g','completed')")
        store.setting_set("model", "deepseek-v4-pro")
        store.setting_set("temperature", 0.5)
        store.setting_set("model", "deepseek-v4-pro-2")  # upsert
        self.assertEqual(store.setting_get("model"), "deepseek-v4-pro-2")
        self.assertEqual(len(store.setting_list()), 2)
        store.credential_set("api-key", "sk-123")
        self.assertEqual(store.credential_get("api-key"), "sk-123")
        self.assertIsNone(store.credential_get("missing"))
        tools = engine._personal_tools("cfg-task", "public")
        self.assertEqual(tools.execute("get_setting", json.dumps({"key": "temperature"})), 0.5)
        self.assertEqual(tools.execute("credential_available", json.dumps({"name": "api-key"})),
                         {"available": True})
        self.assertNotIn("get_credential", [tool["name"] for tool in tools.schemas()])


if __name__ == "__main__":
    unittest.main()
