"""DSH wire-compatible RPC host for AgentFlow's Python backend.

Speaks DeepSeek Harness's /api protocol — unary POST + two WebSocket downlinks —
so DSH's React frontend can run against AgentFlow. Envelope and session shapes
mirror packages/host/apiproxy/src/api/{rpc,host,sessions,events}.schema.ts.

This module is transport-agnostic: it owns the RPC dispatch + session event
store + subscriber fan-out. app.py mounts it on the HTTP/WebSocket routes.
"""

import json
import os
import threading
import time
import uuid
from concurrent import futures
from dataclasses import dataclass, field
from typing import Any

from agentflow.infra import workspace

from agentflow.infra.cancellation import CancellationToken

from agentflow.persistence import store


def rpc_ok(value: Any) -> dict:
    return {"ok": True, "value": value}


def rpc_error(code: str, message: str, details: dict | None = None) -> dict:
    return {"ok": False, "error": {"code": code, "message": message, "details": details or {}}}


@dataclass
class Session:
    id: str
    updated_at: float
    events: list[dict] = field(default_factory=list)
    seq: int = 0
    running: bool = False
    cancelled: bool = False
    cancel_token: CancellationToken = field(default_factory=CancellationToken)

    def emit(self, event_type: str, data: dict) -> dict:
        """Append one durable session event and return it (mirrors SessionEvent)."""
        self.seq += 1
        event = {"type": event_type, "seq": self.seq, "time": time.time(), "data": data}
        self.events.append(event)
        self.updated_at = time.time()
        return event


class DshHost:
    """Persistent session store + RPC dispatch + WebSocket subscriber fan-out.

    The agent loop is injected via `run_prompt` so AgentFlow's Python harness
    can produce DSH-shaped session events without this module knowing the model.
    """

    def __init__(self, version: str = "agentflow-dsh-host", cwd: str | None = None,
                 run_prompt=None, build_tools=None):
        self.version = version
        self.cwd = cwd or ""
        self.sessions: dict[str, Session] = {}
        self._subscribers: set[Any] = set()
        self._lock = threading.Lock()
        self._run_prompt = run_prompt
        self._run_worker = run_prompt
        self._build_tools = build_tools
        self._pending_worker_turns: set[str] = set()
        self._remote_clients: dict[str, dict] = {}  # streamId -> {"clientId", "socket"}
        self._pending_approvals: dict[str, futures.Future] = {}  # eventId -> Future

    def load_sessions(self) -> None:
        """Rebuild DSH projections from SQLite after the application starts."""
        sessions = {}
        for row in store.rows("SELECT id,updated_at FROM dsh_sessions"):
            sessions[row["id"]] = Session(row["id"], row["updated_at"])
        for row in store.rows("SELECT session_id,seq,type,time,data FROM dsh_session_events "
                              "ORDER BY session_id,seq"):
            session = sessions.get(row["session_id"])
            if session is not None:
                session.events.append({"type": row["type"], "seq": row["seq"],
                                       "time": row["time"], "data": json.loads(row["data"])})
                session.seq = row["seq"]
        with self._lock:
            self.sessions = sessions

    def forget_session(self, session_id: str) -> None:
        """Drop the in-memory projection after its task is deleted."""
        with self._lock:
            removed = self.sessions.pop(session_id, None)
            self._pending_worker_turns.discard(session_id)
        if removed is not None:
            self._broadcast({"type": "host/session-removed", "sessionId": session_id})

    # ---- RPC dispatch (method "a.b" -> rpc_a_b) ----

    def dispatch(self, method: str, payload: Any) -> dict:
        if method == "$events/result":
            try:
                self._handle_remote_result(payload or {})
                return rpc_ok(None)
            except Exception as exc:  # noqa: BLE001
                return rpc_error("internal", str(exc))
        handler = getattr(self, "rpc_" + method.replace(".", "_").replace("-", "_"), None)
        if handler is None:
            return rpc_error("internal", f"Unknown method: {method}")
        try:
            return rpc_ok(handler(payload or {}))
        except KeyError as exc:
            return rpc_error("bad-request", f"Missing field: {exc.args[0]}",
                             {"issues": [str(exc)]})
        except Exception as exc:  # noqa: BLE001
            return rpc_error("internal", str(exc))

    # ---- host domain ----

    def rpc_host_describe(self, _payload: dict) -> dict:
        return {
            "version": self.version,
            "cwd": self.cwd,
            "attachedSessions": len(self.sessions),
            "canOpenPath": False,
        }

    # ---- sessions domain ----

    def rpc_session_list(self, _payload: dict) -> dict:
        with self._lock:
            items = [{
                "sessionId": session.id,
                "updatedAt": session.updated_at,
                "running": session.running,
                "blank": len(session.events) == 0,
            } for session in self.sessions.values()]
        return {"items": items}

    def rpc_session_create(self, payload: dict) -> dict:
        session_id = payload.get("sessionId") or uuid.uuid4().hex
        with self._lock:
            if session_id in self.sessions or store.one("SELECT id FROM tasks WHERE id=?", (session_id,)):
                raise ValueError("Session ID already exists")
            now = time.time()
            with store.db() as connection:
                connection.execute("INSERT INTO tasks(id,goal,status,mode,route) "
                                   "VALUES(?,'','completed','agent','agent')", (session_id,))
                connection.execute("INSERT INTO dsh_sessions(id,updated_at) VALUES(?,?)",
                                   (session_id, now))
            self.sessions[session_id] = Session(session_id, now)
        self._broadcast({"type": "host/session-added", "sessionId": session_id, "blank": True})
        return {"sessionId": session_id}

    def rpc_session_prompt(self, payload: dict) -> dict:
        session_id = payload["sessionId"]
        text = "".join(part.get("text", "") for part in payload.get("content", [])
                       if part.get("type") == "text")
        session = self._session(session_id)
        if session.running:
            # Queue instead of rejecting: the prompt runs after the current turn.
            store.run("INSERT INTO pending_messages(id,task_id,body,mode,role) "
                      "VALUES(?,?,?,'agent','user')", (store.new_id(), session_id, text))
            return {"accepted": True, "queued": True}
        if not text.strip():
            raise ValueError("Prompt content must not be empty")
        session.running = True
        if self._run_prompt is not None:
            threading.Thread(target=self._run_prompt, args=(session_id, text), daemon=True).start()
        return {"accepted": True, "queued": False}

    def rpc_session_history(self, payload: dict) -> dict:
        session = self._session(payload["sessionId"])
        return {"events": [{"event": event} for event in session.events], "hasMore": False}

    def rpc_session_cancel(self, payload: dict) -> dict:
        """Stop the running turn: abort the in-flight streamed model call (DSH cancel)."""
        session = self._session(payload["sessionId"])
        with self._lock:
            session.cancelled = True
            session.cancel_token.cancel("Turn cancelled")
        return {"accepted": True}

    def is_cancelled(self, session_id: str) -> bool:
        with self._lock:
            session = self.sessions.get(session_id)
            return bool(session and session.cancelled)

    def reset_cancel(self, session_id: str) -> None:
        with self._lock:
            session = self.sessions.get(session_id)
            if session is not None:
                session.cancelled = False
                session.cancel_token = CancellationToken()

    def token_of(self, session_id: str) -> CancellationToken | None:
        with self._lock:
            session = self.sessions.get(session_id)
            return session.cancel_token if session is not None else None

    # ---- minimal stubs for the other DSH domains the frontend calls at boot ----

    def rpc_workspace_list(self, _payload: dict) -> dict:
        return {"items": [{"workspaceId": "agentflow", "title": "AgentFlow",
                           "path": str(workspace.ROOT), "sessionIds": list(self.sessions),
                           "createdAt": "", "updatedAt": ""}],
                "archivedSessionIds": []}

    def rpc_agentPreset_list(self, _payload: dict) -> dict:
        # AgentFlow is a single preset product; return an empty, non-authorable list.
        return {"presets": [], "authorable": False, "hasDocument": False}

    def rpc_settings_describe(self, _payload: dict) -> dict:
        return {"writable": True, "hasDocument": False,
                "namespaces": [item["key"] for item in store.setting_list()]}

    def rpc_credentials_describe(self, _payload: dict) -> dict:
        return {"credentials": [item["name"] for item in store.credential_list()]}

    def rpc_session_models(self, _payload: dict) -> dict:
        model = os.getenv("AGENTFLOW_MODEL_NAME", "deepseek-v4-pro")
        return {"current": {"provider": "agentflow", "model": model},
                "routable": False, "groups": [], "failures": []}

    def rpc_session_search(self, payload: dict) -> dict:
        query = str(payload.get("query") or "").strip()
        if not query:
            return {"items": []}
        items = [{"sessionId": row["id"], "title": row["goal"]}
                 for row in store.rows("SELECT id,goal FROM tasks WHERE goal LIKE ? LIMIT 20",
                                       (f"%{query}%",))]
        return {"items": items}

    # ---- helpers exposed to the agent loop ----

    def build_tools(self, session_id: str):
        return self._build_tools(session_id) if self._build_tools else None

    def turn_of(self, session_id: str) -> int:
        session = self._session(session_id)
        return sum(1 for event in session.events if event["type"] == "turn/start") + 1

    def set_running(self, session_id: str, running: bool) -> None:
        with self._lock:
            session = self.sessions[session_id]
            session.running = running
            wake = not running and session_id in self._pending_worker_turns
            if wake:
                self._pending_worker_turns.discard(session_id)
                session.running = True
        if wake:
            threading.Thread(target=self._run_worker, args=(session_id, None), daemon=True).start()
            return
        if not running:
            self._drain_queued_prompts(session_id)

    def _drain_queued_prompts(self, session_id: str) -> None:
        """Run the newest queued user prompt after the current turn settles."""
        if self._run_prompt is None:
            return
        pending = store.rows("SELECT id,body,role FROM pending_messages "
                             "WHERE task_id=? AND role='user' ORDER BY rowid", (session_id,))
        if not pending:
            return
        store.run("DELETE FROM pending_messages WHERE task_id=?", (session_id,))
        # Earlier queued prompts become history; the newest drives the next turn.
        for message in pending[:-1]:
            store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,?,?)",
                      (message["id"], session_id, "user", message["body"]))
        text = pending[-1]["body"]
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None or session.running:
                return
            session.running = True
        threading.Thread(target=self._run_prompt, args=(session_id, text), daemon=True).start()

    def schedule_worker_result(self, session_id: str) -> None:
        """Run a background-result turn after the current DSH turn finishes."""
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None:
                return
            if session.running:
                self._pending_worker_turns.add(session_id)
                return
            session.running = True
        threading.Thread(target=self._run_worker, args=(session_id, None), daemon=True).start()

    def emit_session(self, session_id: str, event_type: str, data: dict) -> None:
        with self._lock:
            session = self.sessions[session_id]
            next_seq = session.seq + 1
            now = time.time()
            with store.db() as connection:
                connection.execute("INSERT INTO dsh_session_events(session_id,seq,type,time,data) "
                                   "VALUES(?,?,?,?,?)", (session_id, next_seq, event_type, now,
                                                        json.dumps(data, ensure_ascii=False)))
                connection.execute("UPDATE dsh_sessions SET updated_at=? WHERE id=?", (now, session_id))
            event = {"type": event_type, "seq": next_seq, "time": now, "data": data}
            session.seq = next_seq
            session.events.append(event)
            session.updated_at = now
        self._broadcast({"type": "session/event", "sessionId": session_id, "event": event})

    def complete_session(self, session_id: str, text: str) -> None:
        self.emit_session(session_id, "assistant/message",
                          {"content": [{"type": "text", "text": text}]})

    def _session(self, session_id: str) -> Session:
        with self._lock:
            session = self.sessions.get(session_id)
        if session is None:
            raise KeyError(f"session {session_id} not found")
        return session

    # ---- WebSocket fan-out (mux stream carries session/event + host/* frames) ----

    def subscribe(self, socket: Any) -> None:
        with self._lock:
            self._subscribers.add(socket)

    def unsubscribe(self, socket: Any) -> None:
        with self._lock:
            self._subscribers.discard(socket)

    # ---- Remote Event stream (/api/remote.mux) for approval / ask-user ----

    def register_remote_client(self, stream_id: str, socket: Any) -> str:
        """Bind one logical remote stream to its socket; returns the client id."""
        client_id = uuid.uuid4().hex
        with self._lock:
            self._remote_clients[stream_id] = {"clientId": client_id, "socket": socket}
        return client_id

    def unregister_remote_client(self, stream_id: str) -> None:
        with self._lock:
            self._remote_clients.pop(stream_id, None)

    def _broadcast_remote(self, frame: dict) -> None:
        """Push one Remote Event frame to every open $events stream."""
        with self._lock:
            clients = list(self._remote_clients.items())
        for stream_id, client in clients:
            message = {"type": "item", "streamId": stream_id, "value": frame}
            try:
                client["socket"].send_text(json.dumps(message, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                with self._lock:
                    self._remote_clients.pop(stream_id, None)

    def request_approval(self, session_id: str, tool_name: str,
                         call_id: str | None = None, reason: str | None = None) -> futures.Future:
        """Ask the browser for an 'allowed-once'/'rejected' decision.

        Returns a thread-safe Future resolved by `_handle_remote_result`; the
        agent-loop thread blocks on `.result(timeout)`.
        """
        event_id = uuid.uuid4().hex
        future: futures.Future = futures.Future()
        with self._lock:
            self._pending_approvals[event_id] = future
        request = {"toolName": tool_name}
        if call_id:
            request["callId"] = call_id
        if reason:
            request["reason"] = reason
        self._broadcast_remote({"type": "waterfall", "event": "approval/request",
                                "eventId": event_id, "agentId": session_id,
                                "request": request})
        return future

    def resolve_approval(self, event_id: str, outcome: str) -> bool:
        with self._lock:
            future = self._pending_approvals.pop(event_id, None)
        if future is not None and not future.done():
            future.set_result(outcome)
            return True
        return False

    def _handle_remote_result(self, payload: dict) -> None:
        args = (payload or {}).get("args") or {}
        event_id = args.get("eventId")
        if not event_id:
            return
        outcome = args.get("outcome") or {}
        kind = outcome.get("kind")
        if kind == "result":
            value = outcome.get("value")
            self.resolve_approval(event_id, value if value is not None else "allowed-once")
        elif kind == "rejected":
            self.resolve_approval(event_id, "rejected")
        else:  # 'next' — no client answered the waterfall
            self.resolve_approval(event_id, "unavailable")

    def _broadcast(self, frame: dict) -> None:
        message = {"type": "server-request", "rpcId": "events.mux", "method": "events.mux",
                   "payload": frame}
        payload_text = json.dumps(message, ensure_ascii=False)
        with self._lock:
            sockets = list(self._subscribers)
        for socket in sockets:
            try:
                socket.send_text(payload_text)
            except Exception:  # noqa: BLE001
                with self._lock:
                    self._subscribers.discard(socket)
