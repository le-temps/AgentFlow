"""Workspace instruction loading, ported from DSH `agent-instructions` (reduced).

Reads AGENTS.md / CLAUDE.md from the project root with bounded reads and joins
them into one instruction block. The root-to-cwd ancestor walk, local overlays,
and per-directory dedup from DSH are intentionally omitted — AgentFlow has a
single fixed workspace root.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
MAX_SOURCE_BYTES = 65_536


def load(root: Path = ROOT) -> str:
    """Read bounded workspace instruction files from `root`.

    Returns an empty string when no instruction file exists or all exceed the cap.
    """
    parts = []
    for name in INSTRUCTION_FILES:
        path = root / name
        if not path.is_file() or path.stat().st_size > MAX_SOURCE_BYTES:
            continue
        try:
            content = path.read_text(encoding="utf-8").strip()
        except Exception:
            continue
        if content:
            parts.append(content)
    if not parts:
        return ""
    return "Workspace instructions:\n" + "\n\n".join(parts)
