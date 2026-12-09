"""Bridge AgentFlow's Python agent loop to DSH session events.

Maps python_harness.run_turn's emit events onto the DeepSeek Harness session
vocabulary (turn/start, user/message, step/start, assistant/message, tool/call,
tool/result, step/end, turn/end) with the shapes from
packages/core/session/src/types.ts and packages/llm/llm/src/{message,types}.ts.
"""

import json
import uuid

from agentflow.infra import context

from agentflow.persistence import store

from agentflow.runtime import python_harness


def _mid():
    return uuid.uuid4().hex


def _user_message(text: str) -> dict:
    return {"id": _mid(), "role": "user",
            "content": [{"type": "text", "text": text}], "source": {"kind": "user"}}


def _assistant_message(text: str, calls: list, provider: str, model: str) -> dict:
    content = []
    if text:
        content.append({"type": "text", "text": text})
    for call in calls:
        content.append({"type": "tool-call", "id": call["id"], "name": call["name"],
                        "arguments": call["arguments"]})
    return {"id": _mid(), "role": "assistant", "content": content,
            "source": {"kind": "model", "provider": provider, "model": model}}


def _tool_result_message(call_id: str, result: object) -> dict:
    return {"id": _mid(), "role": "user",
            "content": [{"type": "tool-result", "toolCallId": call_id,
                         "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}],
            "source": {"kind": "tool"}}


def make_run_prompt(host, provider: str = "agentflow", model: str = "agentflow"):
    """Return run_prompt(session_id, text) that emits one full DSH turn.

    The agent loop runs in a worker thread; the caller's RPC response returns
    immediately and the frontend sees the turn stream in over the mux socket.
    """

    def run_prompt(session_id: str, text: str | None) -> None:
        turn = host.turn_of(session_id)
        state = {"step": 0, "turn": turn}
        host.reset_cancel(session_id)

        def emit(kind, **payload):
            step = int(payload.get("step", state["step"])) + 1
            if kind == "harness_step_started":
                host.emit_session(session_id, "step/start", {"turn": turn, "step": step})
            elif kind == "harness_model_reply":
                calls = payload.get("calls") or []
                msg = _assistant_message(str(payload.get("text") or ""), calls, provider, model)
                host.emit_session(session_id, "assistant/message",
                                  {"turn": turn, "step": step, "message": msg})
            elif kind == "tool_call":
                host.emit_session(session_id, "tool/call",
                                  {"turn": turn, "step": step, "callId": payload["call_id"],
                                   "name": payload["tool"], "arguments": payload["arguments"]})
            elif kind == "tool_result":
                result = payload.get("result", {"error": payload.get("error")})
                host.emit_session(session_id, "tool/result",
                                  {"turn": turn, "step": step,
                                   "message": _tool_result_message(payload["call_id"], result),
                                   "error": ({"name": "tool", "code": "tool-error"}
                                             if "error" in payload else None)})
            elif kind == "harness_step_completed":
                host.emit_session(session_id, "step/end", {"turn": turn, "step": step})
            elif kind == "harness_turn_completed":
                host.emit_session(session_id, "turn/end", {"turn": turn, "reason": {"kind": "completed"}})
            state["step"] = int(payload.get("step", state["step"]))

        try:
            host.emit_session(session_id, "turn/start", {"turn": turn})
            if text is not None:
                host.emit_session(session_id, "user/message", _user_message(text))
                store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
                          (store.new_id(), session_id, text))
                store.run("UPDATE tasks SET goal=?,status='running',mode='agent',route='agent' WHERE id=?",
                          (text, session_id))
            else:
                store.run("UPDATE tasks SET status='running',mode='agent',route='agent' WHERE id=?",
                          (session_id,))
            registry = host.build_tools(session_id)
            if registry is not None:
                def approve(name, effect, args):
                    future = host.request_approval(
                        session_id, name,
                        reason=f"允许工具 {name} 执行「{effect}」操作？")
                    try:
                        outcome = future.result(timeout=60.0)
                    except Exception:  # noqa: BLE001
                        outcome = "unavailable"
                    return outcome == "allowed-once"
                registry.approve = approve
            item = store.task(session_id)
            core_memory = python_harness.render_core_memory(store.core_memory_get(session_id))
            store.clear_turn_checkpoint(session_id)
            store.run("UPDATE tasks SET turn_step=0 WHERE id=?", (session_id,))
            def checkpoint(step, history):
                store.save_turn_checkpoint(session_id, step, history)
                store.run("UPDATE tasks SET turn_step=? WHERE id=?", (step, session_id))
            answer, summary = python_harness.run_turn_recovering(
                item["messages"], registry, emit,
                context=context.build_context(),
                is_cancelled=lambda: host.is_cancelled(session_id),
                summary=item.get("conversation_summary") or "",
                core_memory=core_memory, checkpoint=checkpoint)
            if summary != (item.get("conversation_summary") or ""):
                store.run("UPDATE tasks SET conversation_summary=? WHERE id=?", (summary, session_id))
            store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'assistant',?)",
                      (store.new_id(), session_id, answer))
            store.run("UPDATE tasks SET status='completed',result=? WHERE id=?",
                      (answer, session_id))
            store.clear_turn_checkpoint(session_id)
        except python_harness.TurnCancelled:
            # The user stopped this turn at a model/tool boundary.
            host.emit_session(session_id, "turn/end",
                              {"turn": turn, "reason": {"kind": "cancelled"}})
            store.run("UPDATE tasks SET status='paused' WHERE id=?", (session_id,))
        except Exception as exc:  # noqa: BLE001
            # The loop failed mid-turn: close the step/turn with an error reason.
            host.emit_session(session_id, "turn/end", {"turn": turn, "reason": {"kind": "error", "message": str(exc)}})
            error_text = f"执行失败：{exc}"
            host.complete_session(session_id, error_text)
            store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'assistant',?)",
                      (store.new_id(), session_id, error_text))
            store.run("UPDATE tasks SET status='failed',result=? WHERE id=?",
                      (error_text, session_id))
        finally:
            host.set_running(session_id, False)

    return run_prompt
