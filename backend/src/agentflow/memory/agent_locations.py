"""Auto-discover on-disk locations where other agents keep their memory/state.

Follows the CC Switch approach: each agent has a known default config dir
(``~/.claude``, ``~/.codex``, repo ``.workbuddy``, AgentFlow's ``data/``) plus a
configurable override.

Resolution per agent:
  * explicit overrides are authoritative — the first one set wins as the
    canonical location, and ``found`` reflects whether *that* path exists
    (priority: AGENTFLOW_* env -> the agent's own relocation env -> the persisted
    ``settings`` key ``agent_locations``);
  * otherwise probe defaults/alternates and pick the first that exists.

Discovery is read-only and best-effort: probing never writes, and a missing
location is reported (``found=False``), not raised.
"""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DATA_DIR = ROOT / "data"
SETTINGS_KEY = "agent_locations"


@dataclass(frozen=True)
class AgentLocation:
    agent: str
    label: str
    data_dir: Path            # resolved base dir (or db file for agentflow)
    found: bool               # whether data_dir exists on disk
    sources: tuple[str, ...]  # relative files/dirs read under data_dir
    override_env: str         # AgentFlow override env var
    binary: str | None = None  # CLI on PATH, if any

    def as_report(self) -> dict:
        return {
            "agent": self.agent,
            "label": self.label,
            "data_dir": str(self.data_dir),
            "found": self.found,
            "sources": list(self.sources),
            "override_env": self.override_env,
            "binary": self.binary,
        }


def _env(name: str) -> str | None:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else None


def _settings_override(agent: str) -> str | None:
    """Read the persisted per-agent dir override (CC Switch style), best-effort."""
    try:
        from agentflow.persistence import store
        value = store.setting_get(SETTINGS_KEY)
    except Exception:
        return None
    if isinstance(value, dict):
        override = value.get(agent)
        return str(override) if override else None
    return None


def _resolve(explicit: list[Path], candidates: list[Path]) -> tuple[Path, bool]:
    """Explicit overrides are authoritative (found == that path exists);
    otherwise probe candidates for the first existing one."""
    if explicit:
        return explicit[0], explicit[0].exists()
    for path in candidates:
        if path.exists():
            return path, True
    return candidates[0], False


def _explicit(agent: str, env_names: tuple[str, ...]) -> list[Path]:
    out = []
    for name in env_names:
        value = _env(name)
        if value:
            out.append(Path(value))
    override = _settings_override(agent)
    if override:
        out.append(Path(override))
    return out


def _codex() -> AgentLocation:
    explicit = _explicit("codex", ("AGENTFLOW_CODEX_HOME", "CODEX_HOME"))
    candidates = [Path.home() / ".codex"]
    if os.getenv("APPDATA"):
        candidates.append(Path(os.getenv("APPDATA")) / "codex")
    data_dir, found = _resolve(explicit, candidates)
    return AgentLocation("codex", "Codex CLI", data_dir, found,
                         ("session_index.jsonl", "history.jsonl", "memories_1.sqlite"),
                         "AGENTFLOW_CODEX_HOME", shutil.which("codex"))


def _claude() -> AgentLocation:
    explicit = _explicit("claude", ("AGENTFLOW_CLAUDE_HOME", "CLAUDE_CONFIG_DIR"))
    candidates = [Path.home() / ".claude"]
    data_dir, found = _resolve(explicit, candidates)
    return AgentLocation("claude", "Claude Code", data_dir, found,
                         ("history.jsonl",),
                         "AGENTFLOW_CLAUDE_HOME", shutil.which("claude"))


def _workbuddy() -> AgentLocation:
    explicit = _explicit("workbuddy", ("AGENTFLOW_WORKBUDDY_DIR",))
    candidates = [Path.home() / ".workbuddy"]
    data_dir, found = _resolve(explicit, candidates)
    return AgentLocation("workbuddy", "WorkBuddy", data_dir, found,
                         ("memory/",),
                         "AGENTFLOW_WORKBUDDY_DIR", shutil.which("workbuddy"))


def _doubao() -> AgentLocation:
    explicit = _explicit("doubao", ("AGENTFLOW_DOUBAO_DIR",))
    candidates = [Path(os.getenv("APPDATA", "")) / "Doubao",
                  Path(os.getenv("LOCALAPPDATA", "")) / "Doubao"]
    data_dir, found = _resolve(explicit, candidates)
    return AgentLocation("doubao", "豆包", data_dir, found,
                         (),
                         "AGENTFLOW_DOUBAO_DIR", shutil.which("doubao"))


def _agentflow() -> AgentLocation:
    explicit = _explicit("agentflow", ("AGENTFLOW_DB_PATH",))
    candidates = [DEFAULT_DATA_DIR / "agentflow.sqlite3"]
    data_dir, found = _resolve(explicit, candidates)
    return AgentLocation("agentflow", "AgentFlow", data_dir, found,
                         (), "AGENTFLOW_DB_PATH", None)


def discover() -> dict[str, AgentLocation]:
    return {loc.agent: loc for loc in (_codex(), _claude(), _workbuddy(), _doubao(), _agentflow())}


def locations_report() -> list[dict]:
    return [loc.as_report() for loc in discover().values()]


def overrides_report() -> dict:
    try:
        from agentflow.persistence import store
        value = store.setting_get(SETTINGS_KEY)
    except Exception:
        value = None
    return value if isinstance(value, dict) else {}


def set_overrides(overrides: dict) -> dict:
    """Persist per-agent dir overrides (only non-empty values are kept)."""
    cleaned = {k: str(v).strip() for k, v in (overrides or {}).items()
               if isinstance(v, str) and v.strip()}
    from agentflow.persistence import store
    store.setting_set(SETTINGS_KEY, cleaned)
    return cleaned
