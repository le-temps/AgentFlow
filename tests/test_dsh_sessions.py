"""DSH RPC sessions share AgentFlow's durable personal-agent conversation."""

import tempfile
import threading
import time
import json
from pathlib import Path
from unittest.mock import patch

from agentflow import engine

from agentflow.adapters import dsh_bridge, dsh_host

from agentflow.persistence import store

from agentflow.runtime import python_harness


def test_dsh_session_keeps_history_tools_and_events_across_restart():
    with tempfile.TemporaryDirectory() as directory:
        original = store.DB_PATH
        store.DB_PATH = Path(directory) / "sessions.sqlite3"
        try:
            store.init()
            host = dsh_host.DshHost(build_tools=lambda session_id: engine._personal_tools(session_id, "public"))
            host._run_prompt = dsh_bridge.make_run_prompt(host, python_harness)
            session_id = host.rpc_session_create({})["sessionId"]
            seen = []

            def answer(messages, tools, emit, **_kwargs):
                seen.append([message["body"] for message in messages])
                assert "search_messages" in [tool["name"] for tool in tools.schemas()]
                emit("harness_step_started", step=0)
                emit("harness_model_reply", step=0, text=f"回答 {len(seen)}", calls=[])
                emit("harness_step_completed", step=0)
                emit("harness_turn_completed", step=0)
                return f"回答 {len(seen)}"

            with patch.object(python_harness, "run_turn", side_effect=answer):
                host.rpc_session_prompt({"sessionId": session_id,
                                         "content": [{"type": "text", "text": "第一句"}]})
                for _ in range(200):
                    if not host._session(session_id).running:
                        break
                    time.sleep(0.01)
                assert not host._session(session_id).running
                host.rpc_session_prompt({"sessionId": session_id,
                                         "content": [{"type": "text", "text": "第二句"}]})
                for _ in range(200):
                    if not host._session(session_id).running:
                        break
                    time.sleep(0.01)
                assert not host._session(session_id).running

            assert seen == [["第一句"], ["第一句", "回答 1", "第二句"]]
            assert [message["role"] for message in store.task(session_id)["messages"]] == [
                "user", "assistant", "user", "assistant"]
            restored = dsh_host.DshHost()
            restored.load_sessions()
            assert session_id in [row["sessionId"] for row in restored.rpc_session_list({})["items"]]
            assert restored.rpc_session_history({"sessionId": session_id}) == host.rpc_session_history(
                {"sessionId": session_id})
        finally:
            store.DB_PATH = original


def test_background_worker_wakes_dsh_session():
    with tempfile.TemporaryDirectory() as directory:
        original_db = store.DB_PATH
        original_wakeup = engine._dsh_worker_wakeup
        store.DB_PATH = Path(directory) / "sessions.sqlite3"
        try:
            store.init()
            host = dsh_host.DshHost(build_tools=lambda session_id: engine._personal_tools(session_id, "public"))
            host._run_prompt = dsh_bridge.make_run_prompt(host, python_harness)
            host._run_worker = host._run_prompt
            engine._dsh_worker_wakeup = host.schedule_worker_result
            session_id = host.rpc_session_create({})["sessionId"]
            turns = []

            def answer(messages, tools, emit, **_kwargs):
                turns.append(messages)
                if len(turns) == 1:
                    tools.execute("start_agent", json.dumps({"agent": "general", "task": "2+2"}))
                    response = "已派发"
                else:
                    assert any(m["role"] == "worker" and '"result": "4"' in m["body"]
                               for m in messages)
                    response = "后台结果是 4"
                emit("harness_step_started", step=0)
                emit("harness_model_reply", step=0, text=response, calls=[])
                emit("harness_step_completed", step=0)
                emit("harness_turn_completed", step=0)
                return response

            with patch.object(python_harness, "run_turn", side_effect=answer), patch.object(
                    engine, "model", return_value="4"):
                host.rpc_session_prompt({"sessionId": session_id,
                                         "content": [{"type": "text", "text": "算一下"}]})
                for _ in range(300):
                    if store.task(session_id)["result"] == "后台结果是 4" and not host._session(session_id).running:
                        break
                    time.sleep(0.02)
                assert store.task(session_id)["result"] == "后台结果是 4"
                assert not host._session(session_id).running
                for _ in range(100):
                    if store.rows("SELECT id FROM events WHERE task_id=? AND kind='worker_settled'",
                                  (session_id,)):
                        break
                    time.sleep(0.02)
                assert store.rows("SELECT id FROM events WHERE task_id=? AND kind='worker_settled'",
                                  (session_id,))
            assert len(turns) == 2
            assert sorted(m["role"] for m in store.task(session_id)["messages"]) == sorted(
                ["user", "assistant", "worker", "assistant"])
            assert any(event["type"] == "assistant/message" and
                       "后台结果是 4" in json.dumps(event["data"], ensure_ascii=False)
                       for event in host._session(session_id).events)
        finally:
            engine._dsh_worker_wakeup = original_wakeup
            store.DB_PATH = original_db


def test_session_cancel_interrupts_running_turn():
    with tempfile.TemporaryDirectory() as directory:
        original = store.DB_PATH
        store.DB_PATH = Path(directory) / "sessions.sqlite3"
        try:
            store.init()
            host = dsh_host.DshHost(build_tools=lambda sid: engine._personal_tools(sid, "public"))
            host._run_prompt = dsh_bridge.make_run_prompt(host, python_harness)
            session_id = host.rpc_session_create({})["sessionId"]
            cancelled_seen = []

            def blocking_turn(messages, tools, emit, is_cancelled=None, **_kwargs):
                while not (is_cancelled and is_cancelled()):
                    time.sleep(0.01)
                cancelled_seen.append(True)
                raise python_harness.TurnCancelled("cancelled")

            with patch.object(python_harness, "run_turn", side_effect=blocking_turn):
                host.rpc_session_prompt({"sessionId": session_id,
                                         "content": [{"type": "text", "text": "开始"}]})
                for _ in range(100):
                    if host._session(session_id).running:
                        break
                    time.sleep(0.01)
                assert host._session(session_id).running
                host.rpc_session_cancel({"sessionId": session_id})
                for _ in range(200):
                    if not host._session(session_id).running:
                        break
                    time.sleep(0.01)
                assert not host._session(session_id).running
                assert cancelled_seen
                assert store.task(session_id)["status"] == "paused"
                assert any(event["type"] == "turn/end" and
                           event["data"]["reason"]["kind"] == "cancelled"
                           for event in host._session(session_id).events)
        finally:
            time.sleep(0.1)  # let the daemon turn thread finish its DB teardown
            store.DB_PATH = original


def test_concurrent_prompt_queues_instead_of_rejecting():
    with tempfile.TemporaryDirectory() as directory:
        original = store.DB_PATH
        store.DB_PATH = Path(directory) / "sessions.sqlite3"
        try:
            store.init()
            host = dsh_host.DshHost(build_tools=lambda sid: engine._personal_tools(sid, "public"))
            host._run_prompt = dsh_bridge.make_run_prompt(host, python_harness)
            session_id = host.rpc_session_create({})["sessionId"]
            results = []
            gate = threading.Event()

            def answer(messages, tools, emit, **_kwargs):
                results.append([m["body"] for m in messages if m["role"] == "user"])
                if len(results) == 1:
                    gate.wait(5)
                emit("harness_step_started", step=0)
                emit("harness_model_reply", step=0, text=f"回答{len(results)}", calls=[])
                emit("harness_step_completed", step=0)
                emit("harness_turn_completed", step=0)
                return f"回答{len(results)}"

            with patch.object(python_harness, "run_turn", side_effect=answer):
                host.rpc_session_prompt({"sessionId": session_id,
                                         "content": [{"type": "text", "text": "第一"}]})
                for _ in range(100):
                    if host._session(session_id).running:
                        break
                    time.sleep(0.01)
                assert host._session(session_id).running
                second = host.rpc_session_prompt({"sessionId": session_id,
                                                  "content": [{"type": "text", "text": "第二"}]})
                assert second["queued"] is True
                gate.set()
                for _ in range(400):
                    if len(results) == 2 and not host._session(session_id).running:
                        break
                    time.sleep(0.02)
                assert len(results) == 2
                roles = [m["role"] for m in store.task(session_id)["messages"]]
                assert roles.count("user") == 2
        finally:
            time.sleep(0.1)  # let the daemon turn threads finish their DB teardown
            store.DB_PATH = original


def test_rpc_stub_domains_return_real_data():
    with tempfile.TemporaryDirectory() as directory:
        original = store.DB_PATH
        store.DB_PATH = Path(directory) / "rpc.sqlite3"
        try:
            store.init()
            store.run("INSERT INTO tasks(id,goal,status) VALUES('t-search','写日报','completed')")
            store.setting_set("model", "deepseek-v4-pro")
            store.credential_set("api-key", "sk-123")
            host = dsh_host.DshHost()
            assert host.rpc_workspace_list({})["items"][0]["workspaceId"] == "agentflow"
            assert "model" in host.rpc_settings_describe({})["namespaces"]
            assert "api-key" in host.rpc_credentials_describe({})["credentials"]
            search = host.rpc_session_search({"query": "日报"})
            assert [item["sessionId"] for item in search["items"]] == ["t-search"]
        finally:
            store.DB_PATH = original
