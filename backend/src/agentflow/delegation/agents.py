"""Unified external-agent registry for delegation.

Four agents: codex and claude are local CLIs; workbuddy and doubao (豆包) are
desktop GUIs driven through computer-use. Each agent reports its capability,
resolved local data directory, and whether it is reachable right now, so
AgentFlow both knows what each agent can do and can dispatch work to it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from agentflow.infra import cancellation

_TurnCancelled = cancellation.TurnCancelled


@dataclass(frozen=True)
class AgentTurn:
    """One message in a multi-round dialogue (A2A-style task/result semantics)."""
    role: str   # "user" | "assistant"
    text: str


@dataclass
class DelegationResult:
    """Structured result of one delegated subtask, including the dialogue (mutable for follow-ups)."""
    agent: str
    subtask: str
    result: str
    ok: bool
    error: str = ""
    turns: list[AgentTurn] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"agent": self.agent, "subtask": self.subtask, "result": self.result,
                "ok": self.ok, "error": self.error,
                "turns": [{"role": t.role, "text": t.text} for t in self.turns]}


@dataclass(frozen=True)
class AgentSpec:
    name: str
    label: str
    kind: str            # "cli" | "computer_use"
    description: str     # what it can do
    window_title: str    # window title fragment for computer-use focus
    location_env: str    # override env for its local data dir


AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec("codex", "Codex", "cli",
              "读写工作区代码、分析实现、审查与修改变更（只读沙箱）",
              "", "AGENTFLOW_CODEX_HOME"),
    AgentSpec("claude", "Claude Code", "cli",
              "读写工作区代码、分析、规划与实现（只读工具）",
              "", "AGENTFLOW_CLAUDE_HOME"),
    AgentSpec("workbuddy", "CodeBuddy", "cli",
              "读写代码、任务编排与工程实现（CLI）",
              "", "AGENTFLOW_WORKBUDDY_DIR"),
    AgentSpec("doubao", "豆包", "cli",
              "通用对话、写作、文案与综合任务（CLI）",
              "", "AGENTFLOW_DOUBAO_DIR"),
)

_BY_NAME = {spec.name: spec for spec in AGENTS}
_ENABLED_KEY = "enabled_agents"


def enabled_names() -> list[str]:
    """Persisted set of agents the user allows for delegation (default: all four)."""
    from agentflow.persistence import store
    value = store.setting_get(_ENABLED_KEY)
    if isinstance(value, list):
        return [n for n in value if n in _BY_NAME]
    return [spec.name for spec in AGENTS]


def set_enabled(names: list[str]) -> list[str]:
    """Persist which agents are selectable for delegation (only known names kept)."""
    cleaned = list(dict.fromkeys(n for n in names if n in _BY_NAME))
    from agentflow.persistence import store
    store.setting_set(_ENABLED_KEY, cleaned)
    return cleaned


def list_agents() -> list[dict]:
    """Return each agent's capability + reachability + enabled toggle (dynamic self-report)."""
    from agentflow.memory import agent_locations
    locations = agent_locations.discover()
    enabled = set(enabled_names())
    out = []
    for spec in AGENTS:
        loc = locations.get(spec.name)
        out.append({
            "name": spec.name,
            "label": spec.label,
            "kind": spec.kind,
            "description": spec.description,
            "data_dir": str(loc.data_dir) if loc else "",
            "found": bool(loc and loc.found),
            "reachable": _reachable(spec),
            "enabled": spec.name in enabled,
            "window_title": spec.window_title or None,
        })
    return out


def _reachable(spec: AgentSpec) -> bool:
    if spec.kind == "cli":
        from agentflow.delegation import external_agents
        name = "codebuddy" if spec.name == "workbuddy" else spec.name
        return name in external_agents.available()
    if not spec.window_title:
        return False
    try:
        from agentflow.infra import computer_use
        if not computer_use.enabled():
            return False
        for window in computer_use.list_windows():
            if spec.window_title.lower() in window["title"].lower():
                return True
    except Exception:
        return False
    return False


def delegate(agent: str, task: str, task_id: str | None = None,
             source_root=None, timeout: int = 180) -> str:
    """Dispatch a task to one agent by its kind (CLI or computer-use)."""
    spec = _BY_NAME.get(agent)
    if spec is None:
        raise ValueError(f"Unknown agent: {agent} (available: {', '.join(_BY_NAME)})")
    if agent not in enabled_names():
        raise ValueError(f"Agent {agent} is disabled for delegation")
    if not task.strip():
        raise ValueError("Agent task must not be empty")
    if spec.kind == "cli":
        from agentflow.delegation import external_agents
        if agent == "codex":
            return external_agents.run_codex(task_id or "", task,
                                             timeout=timeout, source_root=source_root)
        if agent == "claude":
            return external_agents.run_claude(task_id or "", task,
                                              timeout=timeout, source_root=source_root)
        if agent == "doubao":
            return external_agents.run_doubao(task_id or "", task,
                                              timeout=timeout, source_root=source_root)
        return external_agents.run_codebuddy(task_id or "", task,
                                             timeout=timeout, source_root=source_root)
    return _delegate_computer_use(spec, task)


def _cua_call(name: str, args: dict) -> dict:
    """Call one cua-driver MCP tool (configured via AGENTFLOW_MCP_SERVERS)."""
    from agentflow.adapters import mcp_client
    for server in mcp_client._servers_from_env():
        if server.get("name") == "cua":
            return mcp_client._call_tool(server, name, args)
    raise RuntimeError("cua MCP server is not configured")


def _cua_find_window(title: str) -> tuple[int, int] | None:
    """Return (pid, window_id) for a window whose title contains `title`."""
    import re
    res = _cua_call("list_windows", {})
    for line in res.get("text", "").splitlines():
        if title.lower() not in line.lower():
            continue
        match = re.search(r"\(pid\s+(\d+)\).*\[window_id:\s*(\d+)\]", line)
        if match:
            return int(match.group(1)), int(match.group(2))
    return None


def _cancellable_sleep(seconds: float, cancel_token) -> None:
    """Sleep in small increments, checking the cancel token so Stop is prompt."""
    import time
    deadline = time.time() + seconds
    while time.time() < deadline:
        if cancel_token is not None:
            cancel_token.check()
        time.sleep(min(0.5, max(0.0, deadline - time.time())))


def _delegate_via_cua(spec: AgentSpec, task: str,
                      follow_ups: list[str] | None = None, cancel_token=None) -> tuple[str, list[AgentTurn]]:
    """Drive a GUI agent via cua-driver (background activation + key delivery + OCR read)."""
    found = _cua_find_window(spec.window_title)
    if not found:
        raise RuntimeError(f"cua: no window matches '{spec.window_title}'")
    pid, window_id = found
    turns: list[AgentTurn] = []
    for message in [task] + list(follow_ups or []):
        if cancel_token is not None:
            cancel_token.check()
        _cua_call("bring_to_front", {"pid": pid, "window_id": window_id})
        # Put the text on the clipboard, paste into the app via a background hotkey,
        # and submit with a background return key (no foreground-steal needed).
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(message, win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        _cua_call("hotkey", {"pid": pid, "window_id": window_id, "keys": ["ctrl", "v"]})
        _cua_call("press_key", {"pid": pid, "window_id": window_id, "key": "return"})
        _cancellable_sleep(5, cancel_token)
        # Read the reply: capture the target window's screenshot and OCR it.
        if cancel_token is not None:
            cancel_token.check()
        from agentflow.infra import computer_use
        shot_path = _cua_screenshot_path()
        try:
            _cua_call("get_window_state", {"pid": pid, "window_id": window_id,
                                           "screenshot_out_file": shot_path, "include_screenshot": True})
            ocr = computer_use.ocr_text(shot_path)
            reply = _extract_reply(ocr, message)
        except Exception:
            reply = ""
        turns.append(AgentTurn("user", message))
        turns.append(AgentTurn("assistant", reply or "(未识别到回复)"))
    final = turns[-1].text if turns else ""
    return f"{spec.label} 回复（cua-driver）：\n{final}", turns


def _cua_screenshot_path() -> str:
    from pathlib import Path
    import tempfile
    return str(Path(tempfile.gettempdir()) / "agentflow-cua-shot.png")


def _extract_reply(ocr_text: str, task: str) -> str:
    """Extract the assistant's latest reply from noisy window-OCR text."""
    from agentflow.runtime import gateway
    prompt = (
        "下面是桌面聊天应用窗口截图 OCR 出的文字，夹杂大量界面元素（侧边栏、菜单、历史会话标题等）。"
        f"请只提取该应用对用户消息「{task}」的最新回复正文，忽略一切界面文字。"
        "如果正文里没有回复，返回空。只返回回复正文，不要任何解释。\n\nOCR 文字：\n" + ocr_text[:4000]
    )
    try:
        return gateway.model(prompt).strip()
    except Exception:
        return ""


def _delegate_computer_use(spec: AgentSpec, task: str,
                           follow_ups: list[str] | None = None,
                           cancel_token=None) -> tuple[str, list[AgentTurn]]:
    """Drive a desktop agent via computer-use: send task (+follow-ups), read each reply.

    Tries cua-driver (background, no foreground-steal) first; falls back to the
    pywin32 foreground automation when cua-driver is unavailable. Cancellation is
    re-raised so it is not swallowed by the fallback.
    """
    try:
        return _delegate_via_cua(spec, task, follow_ups, cancel_token)
    except _TurnCancelled:
        raise
    except Exception as exc:  # noqa: BLE001
        from agentflow.infra import computer_use
        if not computer_use.enabled():
            raise RuntimeError(f"Computer use unavailable (cua: {exc})") from exc
        turns: list[AgentTurn] = []
        for message in [task] + list(follow_ups or []):
            if cancel_token is not None:
                cancel_token.check()
            computer_use.send_to_window(spec.window_title, message)
            reply = computer_use.read_window_reply(spec.window_title)
            turns.append(AgentTurn("user", message))
            turns.append(AgentTurn("assistant", reply))
        final = turns[-1].text if turns else ""
        return f"{spec.label} 回复：\n{final}", turns


def dialogue(agent: str, messages: list[str]) -> list[AgentTurn]:
    """Multi-round dialogue with a GUI agent (doubao/workbuddy): send each message, read each reply."""
    spec = _BY_NAME.get(agent)
    if spec is None:
        raise ValueError(f"Unknown agent: {agent}")
    if spec.kind != "computer_use":
        raise ValueError(f"Agent {agent} is not a computer-use (GUI) agent")
    if not messages:
        raise ValueError("dialogue requires at least one message")
    _, turns = _delegate_computer_use(spec, messages[0], messages[1:])
    return turns


def read_agent_memory(agent: str, limit: int = 5) -> str:
    """Read an agent's recent sessions from its local dir (CC Switch style) into a brief."""
    from agentflow.memory import agent_locations
    loc = agent_locations.discover().get(agent)
    if loc is None or not loc.found:
        return ""
    data_dir = loc.data_dir
    lines: list[str] = []
    for name in ("history.jsonl", "session_index.jsonl"):
        path = data_dir / name
        if path.is_file():
            try:
                for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()[-limit:]:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        lines.append(str(obj.get("title") or obj.get("summary")
                                         or obj.get("text") or line[:200]))
                    except Exception:
                        lines.append(line[:200])
            except Exception:
                pass
            break
    memory_dir = data_dir / "memory"
    if memory_dir.is_dir():
        for f in sorted(memory_dir.iterdir())[-limit:]:
            if f.is_file():
                try:
                    lines.append(f.read_text(encoding="utf-8", errors="ignore")[:200])
                except Exception:
                    pass
    if not lines:
        return ""
    return f"{loc.label} 最近记忆：\n" + "\n".join(lines[-limit:])


def _record_delegation(task_id: str | None, agent: str, subtask: str, text: str, ok: bool) -> None:
    from datetime import datetime
    try:
        from agentflow.persistence import store
        store.agent_activity_record([(
            agent, task_id or "", subtask, text[:500],
            datetime.now().isoformat(), "delegation", "external",
            "completed" if ok else "failed")])
    except Exception:
        pass


def _review_delegation(task: str, results: list[DelegationResult]) -> dict:
    """Judge whether the merged results are sufficient; return follow-up questions per agent."""
    from agentflow.runtime import gateway
    summary = "\n".join(f"- {r.agent}: {(r.result or r.error)[:200]}" for r in results)
    prompt = (
        "你是委派协调器的评审员。评估各智能体对总目标的完成情况。"
        "如果所有结果合起来已足够回答总目标，返回 {\"need_more\": false}。"
        "如果某个智能体的结果缺失/不完整/跑偏，返回需要追问的清单：\n"
        f"总目标：{task}\n各智能体结果：\n{summary}\n"
        '只返回 JSON：{"need_more": true, "follow_ups": [{"agent":"...","question":"..."}]} '
        '或 {"need_more": false}，不要输出其他内容。'
    )
    try:
        raw = gateway.model(prompt).strip().removeprefix("```json").removesuffix("```").strip()
        review = json.loads(raw)
        return review if isinstance(review, dict) else {"need_more": False}
    except Exception:
        return {"need_more": False}


def _apply_follow_up(results: list[DelegationResult], agent: str, question: str,
                     task_id: str | None, cancel_token=None) -> None:
    """Send a follow-up to an agent (multi-round) and append the reply to its result."""
    spec = _BY_NAME[agent]
    for r in results:
        if r.agent != agent:
            continue
        try:
            if spec.kind == "computer_use":
                _, turns = _delegate_computer_use(spec, question, cancel_token=cancel_token)
                reply = turns[-1].text if turns else ""
                r.turns.extend(turns)
            else:
                reply = delegate(agent, f"追问：{question}", task_id)
            r.result += f"\n\n追问「{question}」的回复：\n{reply}"
            r.ok = True
            r.error = ""
            _record_delegation(task_id, agent, f"追问：{question}", reply, True)
        except Exception as exc:
            r.ok = False
            r.error = str(exc)
        break


def decompose_and_delegate(task: str, task_id: str | None = None,
                           source_root=None, cancel_token=None) -> dict:
    """Split a complex task across the available agents and delegate one subtask each.

    Splits into as many subtasks as there are enabled+reachable agents (capped at 4),
    injects each agent's recent memory into the routing context, records every
    delegation into the local cross-agent memory, then runs a reviewer feedback loop
    that re-asks agents (multi-round) when the merged result is insufficient.
    Checks ``cancel_token`` between subtasks so a Stop settles as TurnCancelled.
    """
    available = [a for a in list_agents() if a["reachable"] and a["enabled"]]
    if not available:
        raise RuntimeError("No enabled external agent is currently reachable")
    names = [a["name"] for a in available]
    count = min(len(available), 4)
    catalog = "\n".join(
        f"- {a['name']}（{a['label']}）: {a['description']}"
        + (f"\n  {read_agent_memory(a['name'])[:200]}" if read_agent_memory(a['name']) else "")
        for a in available
    )
    from agentflow.runtime import gateway
    prompt = (
        f"你是任务拆分与委派协调器。把下面的复杂任务拆成恰好 {count} 个子任务，"
        "每个子任务分配给一个智能体（名字用 name，不用 label），每个智能体只分配一个子任务。\n"
        f"可用智能体（共 {count} 个，含各自最近记忆）：\n{catalog}\n"
        '只返回 JSON 数组：[{"agent":"...","subtask":"..."}]，不要输出其他内容。\n任务：' + task
    )
    try:
        raw = gateway.model(prompt).strip().removeprefix("```json").removesuffix("```").strip()
        plan = json.loads(raw)
    except Exception:
        plan = []
    if not isinstance(plan, list) or not all(
            isinstance(item, dict) and item.get("subtask") and item.get("agent") in _BY_NAME for item in plan):
        plan = [{"agent": names[i], "subtask": f"{task}（第 {i + 1}/{count} 部分）"} for i in range(count)]
    results: list[DelegationResult] = []
    for item in plan:
        if cancel_token is not None:
            cancel_token.check()
        agent, subtask = item["agent"], item["subtask"]
        turns: list[AgentTurn] = []
        try:
            spec = _BY_NAME[agent]
            if spec.kind == "computer_use":
                result, turns = _delegate_computer_use(spec, subtask, cancel_token=cancel_token)
                ok, error = True, ""
            else:
                result, ok, error = delegate(agent, subtask, task_id, source_root), True, ""
        except Exception as exc:  # noqa: BLE001  one failing subtask must not kill the rest
            result, ok, error = "", False, str(exc)
        results.append(DelegationResult(agent, subtask, result, ok, error, turns))
        _record_delegation(task_id, agent, subtask, result or error, ok)
    if cancel_token is not None:
        cancel_token.check()
    review = _review_delegation(task, results)
    if review.get("need_more") and review.get("follow_ups"):
        for follow_up in review["follow_ups"]:
            if cancel_token is not None:
                cancel_token.check()
            if not isinstance(follow_up, dict):
                continue
            agent = follow_up.get("agent")
            question = follow_up.get("question")
            if agent in _BY_NAME and question:
                _apply_follow_up(results, agent, str(question), task_id, cancel_token)
    return {"plan": plan, "results": [r.as_dict() for r in results]}


def list_delegations(limit: int = 20) -> list[dict]:
    """Return recent delegation records from the cross-agent memory."""
    from agentflow.persistence import store
    rows = store.agent_activity_recent(limit=limit)
    return [r for r in rows if r.get("source") == "delegation"]
