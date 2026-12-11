"""Feishu/Lark bidirectional connector for AgentFlow (self-contained, lark-oapi SDK).

Receives inbound messages over a Feishu long-connection WebSocket
(`im.message.receive_v1` events) and sends text replies via `im.v1.message.create`.
When the agent needs approval for a write tool, an interactive card with 批准/拒绝
buttons is posted to the chat; clicking a button (`card.action.trigger`) resolves
the pending approval, resumes the turn, and posts the final reply.

Credentials come from FEISHU_APP_ID / FEISHU_APP_SECRET; the connection logic is
a minimal, self-contained port of Hermes' Feishu adapter (SDK usage only, no
runtime dependency on Hermes).

Run the bot with:  python -m agentflow.adapters.feishu
"""

import json
import os
import re
import threading
import time
from pathlib import Path

from agentflow.adapters.feishu_emojis import EMOJI_DESCRIPTIONS, reaction_choices

_MARKDOWN_TABLE_RE = re.compile(r"^\|.*\|\n\|[-|: ]+\|", re.MULTILINE)
_MARKDOWN_HINT_RE = re.compile(r"(\*\*|__|`|^#{1,6} |^\s*[-*+] |\[.+?\]\(.+?\)|^> )", re.MULTILINE)


def _load_env() -> None:
    """Load FEISHU_* settings from the workspace .env (env vars take precedence)."""
    path = Path(__file__).resolve().parents[4] / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and key.startswith("FEISHU_") and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


_load_env()

APP_ID = os.getenv("FEISHU_APP_ID", "")
APP_SECRET = os.getenv("FEISHU_APP_SECRET", "")
# "ask" (default) pauses on write tools and posts an approval card to Feishu;
# "full" auto-approves writes; "read_only" blocks writes entirely.
PERMISSION_MODE = os.getenv("FEISHU_PERMISSION_MODE", "ask").strip().lower()

_dedup: set[str] = set()
_dedup_lock = threading.Lock()
_DEDUP_MAX = 2000


def _domain_url() -> str:
    domain = os.getenv("FEISHU_DOMAIN", "feishu").strip().lower()
    return "https://open.larksuite.com" if domain == "lark" else "https://open.feishu.cn"


def _client():
    import lark_oapi as lark
    return lark.Client.builder().app_id(APP_ID).app_secret(APP_SECRET).domain(_domain_url()).build()


def _seen(message_id: str) -> bool:
    """Dedupe inbound messages across WebSocket redelivery; True = already seen."""
    if not message_id:
        return True
    with _dedup_lock:
        if message_id in _dedup:
            return True
        _dedup.add(message_id)
        if len(_dedup) > _DEDUP_MAX:
            _dedup.clear()
        return False


def _build_outbound_payload(content: str) -> tuple[str, str]:
    """Choose a Feishu message type that renders the reply's Markdown.

    - Markdown tables -> interactive card with a `markdown` element (renders tables).
    - Other Markdown (bold/lists/code/links/headings) -> `post` with `md` tags.
    - Plain text -> `text`.
    """
    if _MARKDOWN_TABLE_RE.search(content):
        card = {"config": {"wide_screen_mode": True},
                "elements": [{"tag": "markdown", "content": content}]}
        return "interactive", json.dumps(card, ensure_ascii=False)
    if _MARKDOWN_HINT_RE.search(content):
        post = {"zh_cn": {"content": [[{"tag": "md", "text": content}]]}}
        return "post", json.dumps(post, ensure_ascii=False)
    return "text", json.dumps({"text": content}, ensure_ascii=False)


def send_text(chat_id: str, text: str, reply_to: str | None = None) -> str:
    """Send a reply to a Feishu chat, rendering Markdown; returns the message_id."""
    from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

    client = _client()
    msg_type, payload = _build_outbound_payload(text)
    body = (CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type(msg_type)
            .content(payload)
            .build())
    request = (CreateMessageRequest.builder()
               .receive_id_type("chat_id")
               .request_body(body)
               .build())
    response = client.im.v1.message.create(request)
    if not response.success():
        raise RuntimeError(f"Feishu send failed: [{response.code}] {response.msg}")
    return response.data.message_id


def add_reaction(message_id: str, emoji_type: str) -> None:
    """React to an inbound message using a registered Feishu emoji type."""
    from lark_oapi.api.im.v1 import (
        CreateMessageReactionRequest, CreateMessageReactionRequestBody, Emoji,
    )

    if emoji_type not in EMOJI_DESCRIPTIONS:
        raise ValueError(f"Unsupported Feishu reaction: {emoji_type}")
    body = (CreateMessageReactionRequestBody.builder()
            .reaction_type(Emoji.builder().emoji_type(emoji_type).build())
            .build())
    request = (CreateMessageReactionRequest.builder()
               .message_id(message_id)
               .request_body(body)
               .build())
    response = _client().im.v1.message_reaction.create(request)
    if not response.success():
        raise RuntimeError(f"Feishu reaction failed: [{response.code}] {response.msg}")


def _choose_reaction(text: str) -> str:
    """Let the model select one registered reaction; default to Get on uncertainty."""
    from agentflow.runtime.gateway import model

    prompt = (
        "为下面这条飞书消息选一个恰当的表情回应。只输出一个目录中的 emoji_type，"
        "不要解释。优先礼貌、克制；避免冒犯、亲昵或带有攻击性的表情；不确定时选 Get。\n"
        f"可选表情（标识: 用途）：\n{reaction_choices()}\n"
        f"消息：{json.dumps(text[:2000], ensure_ascii=False)}"
    )
    try:
        choice = model(prompt, timeout_seconds=15).strip().strip('`"')
        return choice if choice in EMOJI_DESCRIPTIONS else "Get"
    except Exception as exc:  # noqa: BLE001
        print(f"[feishu] reaction selection failed: {exc}", flush=True)
        return "Get"


def _acknowledge_message(message_id: str, text: str) -> None:
    try:
        add_reaction(message_id, _choose_reaction(text))
    except Exception as exc:  # noqa: BLE001
        print(f"[feishu] reaction failed for {message_id}: {exc}", flush=True)


def send_approval_card(chat_id: str, tool: str, approval_id: str, task_id: str,
                       message_id: str) -> str:
    """Post an interactive approval card (批准/拒绝 buttons) to a Feishu chat."""
    from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

    client = _client()
    value = {"approval_id": approval_id, "task_id": task_id,
             "chat_id": chat_id, "message_id": message_id, "tool": tool}
    card = {
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue", "title": {"tag": "plain_text", "content": "需要授权"}},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md",
                                    "content": f"AgentFlow 想执行 **{tool}**，是否批准？"}},
            {"tag": "hr"},
            {"tag": "action", "actions": [
                {"tag": "button", "text": {"tag": "plain_text", "content": "✅ 批准"},
                 "type": "primary", "value": {**value, "action": "approve"}},
                {"tag": "button", "text": {"tag": "plain_text", "content": "❌ 拒绝"},
                 "type": "danger", "value": {**value, "action": "deny"}},
            ]},
        ],
    }
    body = (CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type("interactive")
            .content(json.dumps(card, ensure_ascii=False))
            .build())
    request = (CreateMessageRequest.builder()
               .receive_id_type("chat_id")
               .request_body(body)
               .build())
    response = client.im.v1.message.create(request)
    if not response.success():
        raise RuntimeError(f"Feishu card send failed: [{response.code}] {response.msg}")
    return response.data.message_id


def _extract_text(message) -> str:
    """Extract plain text from a Feishu message (text type only)."""
    msg_type = getattr(message, "message_type", "") or ""
    content = getattr(message, "content", "") or ""
    if msg_type == "text":
        try:
            return (json.loads(content) or {}).get("text", "")
        except Exception:
            return content
    return ""


def _is_relevant(message) -> bool:
    """P2P always; group only when the bot is @mentioned (or require_mention off)."""
    chat_type = getattr(message, "chat_type", "") or ""
    if chat_type == "p2p":
        return True
    require_mention = os.getenv("FEISHU_REQUIRE_MENTION", "true").strip().lower() != "false"
    if not require_mention:
        return True
    bot_open_id = os.getenv("FEISHU_BOT_OPEN_ID", "").strip()
    if not bot_open_id:
        return False
    mentions = getattr(message, "mentions", None) or []
    return any(getattr(mention, "key", "") == bot_open_id for mention in mentions)


def _is_allowed(sender) -> bool:
    """Restrict the bot to FEISHU_ALLOWED_USERS (comma-separated open_ids); empty = open."""
    allowed = os.getenv("FEISHU_ALLOWED_USERS", "").strip()
    if not allowed:
        return True
    sender_id = getattr(sender, "sender_id", "") or ""
    ids = {x.strip() for x in allowed.split(",") if x.strip()}
    return not ids or sender_id in ids


def _resolved_card(tool: str, decision: str) -> dict:
    """Build the in-place card update shown after the user decides (已批准/已拒绝)."""
    approved = decision == "approved"
    return {
        "config": {"wide_screen_mode": True},
        "header": {"template": "green" if approved else "red",
                   "title": {"tag": "plain_text",
                             "content": "已批准 ✅" if approved else "已拒绝 ❌"}},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md",
                                    "content": f"**{tool}** 已处理。"}},
        ],
    }


def _build_card_action_handler(engine, store, send):
    """Return a card.action.trigger handler that resolves approvals and resumes the turn."""
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        CallBackCard, P2CardActionTriggerResponse)

    def _response(tool="", decision=None):
        response = P2CardActionTriggerResponse()
        if decision:
            card = CallBackCard()
            card.type = "raw"
            card.data = _resolved_card(tool, decision)
            response.card = card
        return response

    def handler(data):
        event = getattr(data, "event", None)
        action = getattr(event, "action", None) if event else None
        value = getattr(action, "value", {}) or {}
        if not isinstance(value, dict):
            return _response()
        action_name = value.get("action")
        approval_id = value.get("approval_id")
        task_id = value.get("task_id")
        chat_id = value.get("chat_id")
        tool_name = value.get("tool", "")
        if action_name not in {"approve", "deny"} or not approval_id or not task_id or not chat_id:
            return _response()
        decision = "approved" if action_name == "approve" else "denied"
        print(f"[feishu] card action: {action_name} approval={approval_id} task={task_id}", flush=True)
        try:
            if not store.try_decide_approval(task_id, approval_id, decision):
                return _response()
            engine.resume(task_id)
        except Exception as exc:  # noqa: BLE001
            print(f"[feishu] card action error: {exc}", flush=True)
            return _response()

        def watch() -> None:
            for _ in range(240):
                item = store.task(task_id)
                if item and item["status"] in {"completed", "failed", "paused"}:
                    break
                time.sleep(0.5)
            answer = (store.task(task_id) or {}).get("result") or ""
            if answer:
                try:
                    send(chat_id, answer)
                except Exception as exc:  # noqa: BLE001
                    print(f"[feishu] reply failed: {exc}", flush=True)

        threading.Thread(target=watch, daemon=True).start()
        return _response(tool_name, decision)

    return handler


def run(on_message, on_card_action=None) -> None:
    """Block on the Feishu WebSocket; dispatch messages and (optionally) card actions."""
    from lark_oapi.event.dispatcher_handler import EventDispatcherHandler
    from lark_oapi.ws import Client as WSClient

    def _dispatch(data) -> None:
        event = getattr(data, "event", None)
        if event is None:
            return
        message = getattr(event, "message", None)
        sender = getattr(event, "sender", None)
        print(f"[feishu] dispatch: type={getattr(message, 'message_type', '')} "
              f"chat_type={getattr(message, 'chat_type', '')} "
              f"chat_id={getattr(message, 'chat_id', '')}", flush=True)
        if not message or not sender:
            return
        if not _is_allowed(sender):
            print("[feishu] dispatch: sender not allowed", flush=True)
            return
        if not _is_relevant(message):
            print("[feishu] dispatch: filtered (not relevant)", flush=True)
            return
        chat_id = getattr(message, "chat_id", "")
        message_id = getattr(message, "message_id", "")
        text = _extract_text(message)
        print(f"[feishu] dispatch: text={text!r}", flush=True)
        if chat_id and text and not _seen(message_id):
            on_message(chat_id, text, message_id)

    builder = (EventDispatcherHandler.builder("", "")
               .register_p2_im_message_receive_v1(_dispatch))
    if on_card_action:
        builder = builder.register_p2_card_action_trigger(on_card_action)
    handler = builder.build()
    client = WSClient(APP_ID, APP_SECRET, event_handler=handler, domain=_domain_url())
    client.start()


def _handle_message(chat_id: str, text: str, message_id: str, chat_lock, engine, store,
                    send, send_card=None) -> None:
    """Route one Feishu message to AgentFlow and reply (chat->task binding persisted)."""
    with chat_lock:
        task_id = store.feishu_chat_task(chat_id)
        if task_id is None or store.one("SELECT id FROM tasks WHERE id=?", (task_id,)) is None:
            task_id = engine.create(text, mode="agent", permission_mode=PERMISSION_MODE,
                                    origin="feishu")
            store.feishu_chat_set(chat_id, task_id)
        else:
            engine.receive_message(task_id, text, mode="agent")
    # Wait for the agent turn to settle, then reply (bounded wait).
    for _ in range(240):
        item = store.task(task_id)
        if item and item["status"] in {"completed", "failed", "paused", "waiting_approval"}:
            break
        time.sleep(0.5)
    item = store.task(task_id)
    if item and item["status"] == "waiting_approval":
        if send_card:
            pending = store.pending_approvals(task_id)
            if pending:
                approval = pending[0]
                send_card(chat_id, approval["tool"], approval["id"], task_id, message_id)
                return
        send(chat_id, "（此操作需要授权。请在桌面端 AgentFlow 里批准后重试。）")
        return
    answer = (item or {}).get("result") or ""
    if answer:
        try:
            send(chat_id, answer, reply_to=message_id)
        except Exception as exc:  # noqa: BLE001
            send(chat_id, f"（回复发送失败：{exc}）")


def run_bot() -> None:
    """Run the Feishu bot: route inbound messages to AgentFlow and reply automatically."""
    from agentflow import engine
    from agentflow.persistence import store

    chat_lock = threading.Lock()

    def on_message(chat_id: str, text: str, message_id: str) -> None:
        threading.Thread(target=_acknowledge_message, args=(message_id, text), daemon=True).start()
        threading.Thread(
            target=_handle_message,
            args=(chat_id, text, message_id, chat_lock, engine, store, send_text, send_approval_card),
            daemon=True,
        ).start()

    on_card_action = _build_card_action_handler(engine, store, send_text)
    run(on_message, on_card_action)


if __name__ == "__main__":
    if not APP_ID or not APP_SECRET:
        raise SystemExit("Set FEISHU_APP_ID and FEISHU_APP_SECRET to run the Feishu bot.")
    run_bot()
