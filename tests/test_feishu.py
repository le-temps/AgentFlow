"""Feishu connector tests."""

import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from agentflow.adapters import feishu


def test_extract_text():
    message = SimpleNamespace(message_type="text", content=json.dumps({"text": "你好"}))
    assert feishu._extract_text(message) == "你好"


def test_extract_text_ignores_non_text():
    message = SimpleNamespace(message_type="image", content="{}")
    assert feishu._extract_text(message) == ""


def test_send_text_returns_message_id():
    response = SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id="msg-1"))
    client = SimpleNamespace(
        im=SimpleNamespace(
            v1=SimpleNamespace(
                message=SimpleNamespace(create=lambda request: response))))
    with patch.object(feishu, "_client", return_value=client):
        assert feishu.send_text("oc_123", "hello") == "msg-1"


def test_domain_url_default_and_lark():
    with patch.dict(feishu.os.environ, {}, clear=True):
        assert "open.feishu.cn" in feishu._domain_url()
    with patch.dict(feishu.os.environ, {"FEISHU_DOMAIN": "lark"}):
        assert "open.larksuite.com" in feishu._domain_url()


def test_is_relevant_p2p_always():
    assert feishu._is_relevant(SimpleNamespace(chat_type="p2p"))


def test_is_relevant_group_requires_mention():
    env = {"FEISHU_BOT_OPEN_ID": "ou_bot", "FEISHU_REQUIRE_MENTION": "true"}
    with patch.dict(feishu.os.environ, env):
        mentioned = SimpleNamespace(chat_type="group", mentions=[SimpleNamespace(key="ou_bot")])
        not_mentioned = SimpleNamespace(chat_type="group", mentions=[SimpleNamespace(key="ou_other")])
        assert feishu._is_relevant(mentioned)
        assert not feishu._is_relevant(not_mentioned)


def test_seen_dedup():
    feishu._dedup.clear()
    try:
        assert feishu._seen("m1") is False
        assert feishu._seen("m1") is True
        assert feishu._seen("m2") is False
    finally:
        feishu._dedup.clear()


def test_handle_message_creates_task_and_replies():
    import threading
    from unittest.mock import MagicMock

    engine = MagicMock()
    engine.create.return_value = "task-1"
    store = MagicMock()
    store.one.return_value = None
    store.task.return_value = {"status": "completed", "result": "你好！"}
    sent = []
    chat_tasks, chat_lock = {}, threading.Lock()
    with patch.object(feishu.time, "sleep", return_value=None):
        feishu._handle_message("oc_123", "你好", "m1", chat_tasks, chat_lock, engine, store,
                               lambda chat_id, text, reply_to=None: sent.append((chat_id, text, reply_to)))
    assert engine.create.called
    assert engine.create.call_args[1]["mode"] == "agent"
    assert engine.create.call_args[1]["permission_mode"] == "ask"
    assert chat_tasks["oc_123"] == "task-1"
    assert sent == [("oc_123", "你好！", "m1")]


def test_handle_message_followup_reuses_task():
    import threading
    from unittest.mock import MagicMock

    engine = MagicMock()
    store = MagicMock()
    store.one.return_value = {"id": "task-1"}
    store.task.return_value = {"status": "completed", "result": "回复2"}
    sent = []
    chat_tasks = {"oc_123": "task-1"}
    chat_lock = threading.Lock()
    with patch.object(feishu.time, "sleep", return_value=None):
        feishu._handle_message("oc_123", "继续", "m2", chat_tasks, chat_lock, engine, store,
                               lambda chat_id, text, reply_to=None: sent.append((chat_id, text, reply_to)))
    assert not engine.create.called
    assert engine.receive_message.called
    assert sent == [("oc_123", "回复2", "m2")]


def test_handle_message_waiting_approval_prompts_user():
    import threading
    from unittest.mock import MagicMock

    engine = MagicMock()
    engine.create.return_value = "task-1"
    store = MagicMock()
    store.one.return_value = None
    store.task.return_value = {"status": "waiting_approval", "result": ""}
    sent = []
    chat_tasks, chat_lock = {}, threading.Lock()
    with patch.object(feishu.time, "sleep", return_value=None):
        feishu._handle_message("oc_123", "帮我跑个命令", "m3", chat_tasks, chat_lock, engine, store,
                               lambda chat_id, text, reply_to=None: sent.append((chat_id, text, reply_to)))
    assert sent and "授权" in sent[0][1]


def test_handle_message_waiting_approval_sends_card():
    import threading
    from unittest.mock import MagicMock

    engine = MagicMock()
    engine.create.return_value = "task-1"
    store = MagicMock()
    store.one.return_value = None
    store.task.return_value = {"status": "waiting_approval", "result": ""}
    store.pending_approvals.return_value = [{"id": "ap-1", "tool": "run_command",
                                             "effect": "write", "arguments": "{}"}]
    cards = []
    chat_tasks, chat_lock = {}, threading.Lock()
    with patch.object(feishu.time, "sleep", return_value=None):
        feishu._handle_message(
            "oc_123", "帮我跑个命令", "m4", chat_tasks, chat_lock, engine, store,
            lambda chat_id, text, reply_to=None: None,
            send_card=lambda chat_id, tool, approval_id, task_id, message_id: cards.append(
                (chat_id, tool, approval_id, task_id)))
    assert cards == [("oc_123", "run_command", "ap-1", "task-1")]


def test_card_action_handler_decides_and_resumes():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    engine = MagicMock()
    store = MagicMock()
    store.try_decide_approval.return_value = True
    store.task.return_value = {"status": "completed", "result": "已批准完成"}
    sent = []
    handler = feishu._build_card_action_handler(
        engine, store, lambda chat_id, text, reply_to=None: sent.append((chat_id, text)))
    data = SimpleNamespace(event=SimpleNamespace(action=SimpleNamespace(
        value={"action": "approve", "approval_id": "ap-1", "task_id": "task-1",
               "chat_id": "oc_1", "tool": "run_command"})))
    with patch.object(feishu.time, "sleep", return_value=None):
        resp = handler(data)
    time.sleep(0.3)  # let the watcher thread finish
    assert store.try_decide_approval.called
    assert engine.resume.called
    assert sent == [("oc_1", "已批准完成")]
    # the card updates in-place to 已批准
    assert resp.card is not None
    assert resp.card.type == "raw"
    assert "已批准" in json.dumps(resp.card.data, ensure_ascii=False)


def test_build_outbound_payload_plain():
    assert feishu._build_outbound_payload("hello")[0] == "text"


def test_build_outbound_payload_markdown():
    msg_type, payload = feishu._build_outbound_payload("**bold** and - list")
    assert msg_type == "post"
    assert '"md"' in payload


def test_build_outbound_payload_table():
    msg_type, payload = feishu._build_outbound_payload("|a|b|\n|-|-|\n|1|2|")
    assert msg_type == "interactive"
    assert "markdown" in payload
