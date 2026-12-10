"""Unified external-agent registry for delegation.

Four agents: codex and claude are local CLIs; workbuddy and doubao (豆包) are
desktop GUIs driven through computer-use. Each agent reports its capability,
resolved local data directory, and whether it is reachable right now, so
AgentFlow both knows what each agent can do and can dispatch work to it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass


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
    AgentSpec("workbuddy", "WorkBuddy", "computer_use",
              "任务委派与工作流编排（GUI 交互）",
              "workbuddy", "AGENTFLOW_WORKBUDDY_DIR"),
    AgentSpec("doubao", "豆包", "computer_use",
              "通用对话、写作、文案与综合任务（GUI 交互）",
              "豆包", "AGENTFLOW_DOUBAO_DIR"),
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
        return spec.name in external_agents.available()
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
        return external_agents.run_claude(task_id or "", task,
                                          timeout=timeout, source_root=source_root)
    return _delegate_computer_use(spec, task)


def _delegate_computer_use(spec: AgentSpec, task: str) -> str:
    """Drive a desktop agent via computer-use: focus window, type task, read the reply."""
    from agentflow.infra import computer_use
    if not computer_use.enabled():
        raise RuntimeError("Computer use is only available on Windows")
    computer_use.focus_window(spec.window_title)
    computer_use.type_text(task)
    computer_use.press_key("enter")
    import time
    time.sleep(5)  # give the agent time to start replying
    shot = computer_use.screenshot_window(spec.window_title)
    try:
        reply = computer_use.read_window_text(spec.window_title)
        source = "UIA"
        if len(reply.strip()) <= len(spec.label):  # UIA only saw the title -> OCR fallback
            reply = computer_use.ocr_text(shot["path"])
            source = "OCR"
    except Exception:
        reply = computer_use.ocr_text(shot["path"])
        source = "OCR"
    return f"{spec.label} 回复（{source} 识别）：\n{reply}\n\n窗口截图：{shot['path']}"


def decompose_and_delegate(task: str, task_id: str | None = None,
                           source_root=None) -> dict:
    """Split a complex task across the available agents and delegate one subtask each.

    Splits into as many subtasks as there are enabled+reachable agents (capped at 4),
    assigns each subtask to a distinct agent, records every delegation into the local
    cross-agent memory (agent_activity), and returns per-agent results.
    """
    from datetime import datetime
    available = [a for a in list_agents() if a["reachable"] and a["enabled"]]
    if not available:
        raise RuntimeError("No enabled external agent is currently reachable")
    names = [a["name"] for a in available]
    count = min(len(available), 4)
    catalog = "\n".join(f"- {a['name']}（{a['label']}）: {a['description']}" for a in available)
    from agentflow.runtime import gateway
    prompt = (
        f"你是任务拆分与委派协调器。把下面的复杂任务拆成恰好 {count} 个子任务，"
        "每个子任务分配给一个智能体（名字用 name，不用 label），每个智能体只分配一个子任务。\n"
        f"可用智能体（共 {count} 个）：\n{catalog}\n"
        '只返回 JSON 数组：[{"agent":"...","subtask":"..."}]，不要输出其他内容。\n任务：' + task
    )
    try:
        raw = gateway.model(prompt).strip().removeprefix("```json").removesuffix("```").strip()
        plan = json.loads(raw)
    except Exception:
        plan = []
    if not isinstance(plan, list) or not all(isinstance(item, dict) and item.get("subtask") and item.get("agent") in _BY_NAME for item in plan):
        # Fallback: split the task evenly across the available agents.
        plan = [{"agent": names[i], "subtask": f"{task}（第 {i + 1}/{count} 部分）"} for i in range(count)]
    results = []
    for item in plan:
        agent = item["agent"]
        subtask = item["subtask"]
        try:
            result = delegate(agent, subtask, task_id, source_root)
            ok, error = True, ""
        except Exception as exc:  # noqa: BLE001  one failing subtask must not kill the rest
            result, ok, error = "", False, str(exc)
        results.append({"agent": agent, "subtask": subtask, "result": result,
                        "error": error, "ok": ok})
        try:
            from agentflow.persistence import store
            store.agent_activity_record([(
                agent, task_id or "", subtask, (result or error)[:500],
                datetime.now().isoformat(), "delegation", "external",
                "completed" if ok else "failed")])
        except Exception:
            pass
    return {"plan": plan, "results": results}


def list_delegations(limit: int = 20) -> list[dict]:
    """Return recent delegation records from the cross-agent memory."""
    from agentflow.persistence import store
    rows = store.agent_activity_recent(limit=limit)
    return [r for r in rows if r.get("source") == "delegation"]
