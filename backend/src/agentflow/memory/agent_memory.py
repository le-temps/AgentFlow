"""Cross-agent local-directory memory extraction.

Reads the on-disk state of other agents (Codex CLI, Claude Code, AgentFlow
itself, workbuddy) into a unified activity feed and renders a "what is the
user working on right now" brief. Read-only and best-effort: every source is
isolated, so a missing, unreadable, or locked store never breaks the whole
extraction and is reported as a skipped source.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from pathlib import Path

from agentflow.memory import agent_locations

ROOT = Path(__file__).resolve().parents[4]          # repo root
DATA_DIR = ROOT / "data"


def _data_dir(agent: str) -> Path:
    """Resolved on-disk location for an agent (auto-discovered, overridable)."""
    return agent_locations.discover()[agent].data_dir


@dataclass
class AgentActivity:
    agent: str          # codex | claude | agentflow | workbuddy
    session_id: str
    title: str
    summary: str
    happened_at: str    # normalized ISO-8601 (UTC), sortable
    source: str         # provenance: file path or db+table
    project: str = ""
    status: str = ""

    def to_row(self) -> tuple:
        return (self.agent, self.session_id, self.title, self.summary,
                self.happened_at, self.source, self.project, self.status)


def _iso(value) -> str:
    """Normalize a handful of timestamp formats to ISO-8601 UTC."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):                     # ms or s epoch
        v = float(value)
        if v > 1e12:                                        # milliseconds
            v = v / 1000.0
        try:
            return datetime.fromtimestamp(v, tz=timezone.utc).isoformat(timespec="seconds")
        except (ValueError, OSError):
            return str(value)
    s = str(value).strip()
    if not s:
        return ""
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return s


def _read_lines(path: Path) -> list[str]:
    """Read all lines; files are local personal logs, MB-scale at most."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _first_line(text: str, width: int = 80) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    line = text.splitlines()[0]
    return line if len(line) <= width else line[: width - 1] + "…"


# ---------------------------------------------------------------- codex
def parse_codex_sessions(limit: int = 40) -> tuple[list[AgentActivity], str]:
    """Codex `~/.codex/session_index.jsonl`: {id, thread_name, updated_at}."""
    path = _data_dir("codex") / "session_index.jsonl"
    if not path.is_file():
        return [], f"codex session_index missing ({path})"
    acts: list[AgentActivity] = []
    for line in _read_lines(path):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        name = obj.get("thread_name") or "(未命名会话)"
        acts.append(AgentActivity(
            agent="codex", session_id=obj.get("id", ""),
            title=_first_line(name), summary=name,
            happened_at=_iso(obj.get("updated_at")), source=str(path)))
    return acts, ""


def parse_codex_history(limit: int = 40) -> tuple[list[AgentActivity], str]:
    """Codex `~/.codex/history.jsonl`: recent prompts (schema varies)."""
    path = _data_dir("codex") / "history.jsonl"
    if not path.is_file():
        return [], f"codex history missing ({path})"
    acts: list[AgentActivity] = []
    for line in _read_lines(path):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        text = (obj.get("prompt") or obj.get("text") or obj.get("content")
                or obj.get("message") or obj.get("query") or "")
        if not text:
            continue
        if isinstance(text, (list, dict)):
            text = json.dumps(text, ensure_ascii=False)
        ts = obj.get("timestamp") or obj.get("ts") or obj.get("created_at") or obj.get("time")
        acts.append(AgentActivity(
            agent="codex", session_id=str(obj.get("session_id") or obj.get("thread_id") or ""),
            title=_first_line(str(text)), summary=str(text)[:400],
            happened_at=_iso(ts), source=str(path)))
    return acts, ""


def parse_codex_memories(limit: int = 40) -> tuple[list[AgentActivity], str]:
    """Codex `~/.codex/memories_1.sqlite`: best-effort, schema unknown."""
    path = _data_dir("codex") / "memories_1.sqlite"
    if not path.is_file():
        return [], f"codex memories missing ({path})"
    acts: list[AgentActivity] = []
    try:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=3)
    except Exception as exc:
        return [], f"codex memories unreadable ({exc})"
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        for t in tables:
            cols = [c[1] for c in con.execute(f"PRAGMA table_info('{t}')").fetchall()]
            text_col = next((c for c in ("content", "text", "memory", "fact", "note",
                                         "value", "body") if c in cols), None)
            time_col = next((c for c in ("created_at", "updated_at", "timestamp",
                                         "time", "date") if c in cols), None)
            if not text_col:
                continue
            order = f"ORDER BY {time_col} DESC" if time_col else ""
            q = f'SELECT * FROM "{t}" {order} LIMIT {limit}'
            for row in con.execute(q).fetchall():
                d = dict(zip(cols, row))
                text = str(d.get(text_col) or "")
                acts.append(AgentActivity(
                    agent="codex", session_id=str(d.get("id", "")), title=_first_line(text),
                    summary=text[:400], happened_at=_iso(d.get(time_col)), source=f"{path}:{t}"))
    except Exception as exc:
        return acts, f"codex memories scan failed ({exc})"
    finally:
        con.close()
    return acts, ""


# ---------------------------------------------------------------- claude
def parse_claude_history(limit: int = 40) -> tuple[list[AgentActivity], str]:
    """Claude `~/.claude/history.jsonl`: {display, timestamp(ms), project, sessionId}."""
    path = _data_dir("claude") / "history.jsonl"
    if not path.is_file():
        return [], f"claude history missing ({path})"
    acts: list[AgentActivity] = []
    for line in _read_lines(path):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        text = obj.get("display") or ""
        if not text:
            continue
        acts.append(AgentActivity(
            agent="claude", session_id=obj.get("sessionId", ""),
            title=_first_line(str(text)), summary=str(text)[:400],
            happened_at=_iso(obj.get("timestamp")), project=obj.get("project", ""),
            source=str(path)))
    return acts, ""


# ---------------------------------------------------------------- agentflow
def parse_agentflow_tasks(limit: int = 40) -> tuple[list[AgentActivity], str]:
    """AgentFlow's own SQLite: recent tasks (goal, status, created_at)."""
    path = _data_dir("agentflow")
    if not path.is_file():
        return [], f"agentflow db missing ({path})"
    acts: list[AgentActivity] = []
    try:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=3)
    except Exception as exc:
        return [], f"agentflow db unreadable ({exc})"
    try:
        for row in con.execute(
                "SELECT id, goal, status, created_at FROM tasks "
                "ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall():
            goal = row[1] or ""
            acts.append(AgentActivity(
                agent="agentflow", session_id=row[0], title=_first_line(goal),
                summary=goal[:400], happened_at=_iso(row[3]), status=row[2] or "",
                source=str(path)))
    except Exception as exc:
        return acts, f"agentflow tasks scan failed ({exc})"
    finally:
        con.close()
    return acts, ""


# ---------------------------------------------------------------- workbuddy
def parse_workbuddy(limit: int = 20) -> tuple[list[AgentActivity], str]:
    """workbuddy's `.workbuddy/memory/` text files (best-effort)."""
    base = _data_dir("workbuddy")
    if not base.is_dir():
        return [], f"workbuddy missing ({base})"
    acts: list[AgentActivity] = []
    mem_dir = base / "memory"
    files = sorted(mem_dir.glob("**/*")) if mem_dir.is_dir() else []
    for f in [p for p in files if p.is_file()][-limit:]:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        acts.append(AgentActivity(
            agent="workbuddy", session_id=f.name, title=_first_line(text),
            summary=text[:400], happened_at=_iso(f.stat().st_mtime), source=str(f)))
    if not acts:
        return [], "workbuddy memory empty"
    return acts, ""


SOURCES = (
    ("codex sessions", parse_codex_sessions),
    ("codex history", parse_codex_history),
    ("codex memories", parse_codex_memories),
    ("claude history", parse_claude_history),
    ("agentflow tasks", parse_agentflow_tasks),
    ("workbuddy memory", parse_workbuddy),
)


def collect(sources: tuple[str, ...] | None = None, limit: int = 40,
            recent_days: int | None = None,
            max_items: int = 200) -> tuple[list[AgentActivity], dict]:
    """Run all (or selected) parsers; return activities + per-source notes."""
    selected = dict(SOURCES) if sources is None else {k: v for k, v in SOURCES if k in sources}
    activities: list[AgentActivity] = []
    notes: dict[str, str] = {}
    for name, fn in selected.items():
        try:
            acts, note = fn(limit=limit)
        except Exception as exc:  # never let one source kill the whole scan
            acts, note = [], f"{name} failed ({exc})"
        activities.extend(acts)
        if note:
            notes[name] = note
    activities.sort(key=lambda a: a.happened_at, reverse=True)
    if recent_days:
        cutoff = datetime.now(timezone.utc).isoformat(timespec="seconds")
        # keep items whose timestamp parses and is within the window
        try:
            from datetime import timedelta
            lo = (datetime.now(timezone.utc) - timedelta(days=recent_days))
            def keep(a: AgentActivity) -> bool:
                try:
                    return datetime.fromisoformat(a.happened_at) >= lo
                except ValueError:
                    return True  # unparseable timestamp: keep rather than drop
            activities = [a for a in activities if keep(a)]
        except Exception:
            pass
    return activities[:max_items], notes


def render_brief(activities: list[AgentActivity], notes: dict | None = None,
                 title: str = "当前在做什么") -> str:
    lines = [f"# {title}", ""]
    by_agent: dict[str, int] = {}
    for a in activities:
        by_agent[a.agent] = by_agent.get(a.agent, 0) + 1
    if not activities:
        lines.append("（没有抽取到任何近期活动）")
    else:
        lines.append("## 来源分布")
        for ag, n in sorted(by_agent.items(), key=lambda kv: -kv[1]):
            lines.append(f"- {ag}: {n}")
        lines.append("")
        lines.append("## 最近活动（按时间倒序）")
        cur = None
        for a in activities[:60]:
            if a.agent != cur:
                cur = a.agent
                lines.append(f"\n### {cur}")
            proj = f" · {a.project}" if a.project else ""
            status = f" · [{a.status}]" if a.status else ""
            lines.append(f"- `{a.happened_at or '时间未知'}` {a.title}{proj}{status}")
            if a.summary and a.summary != a.title:
                lines.append(f"  - {a.summary[:160]}")
    if notes:
        skipped = [f"{k}（{v}）" for k, v in notes.items() if v]
        if skipped:
            lines.append("\n## 跳过/受限的来源")
            for s in skipped:
                lines.append(f"- {s}")
    return "\n".join(lines) + "\n"


def render_activities(activities: list[AgentActivity]) -> str:
    """JSONL of normalized activity records (for storage/ingestion)."""
    return "\n".join(json.dumps(asdict(a), ensure_ascii=False) for a in activities)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Extract cross-agent local-directory memory")
    ap.add_argument("--days", type=int, default=None, help="only recent N days")
    ap.add_argument("--limit", type=int, default=40, help="rows per source")
    ap.add_argument("--jsonl", action="store_true", help="emit JSONL activities instead of a brief")
    ap.add_argument("--source", action="append", help="restrict to a named source (repeatable)")
    args = ap.parse_args()
    acts, notes = collect(sources=tuple(args.source) if args.source else None,
                          limit=args.limit, recent_days=args.days)
    if args.jsonl:
        print(render_activities(acts))
    else:
        print(render_brief(acts, notes))
