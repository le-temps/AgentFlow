"""Filesystem tools, ported from DSH `fs` package (reduced).

Read-only discovery over the workspace: list_dir, glob, and grep. File read/write
is already covered by AgentFlow's `read_document`/`write_document` tools. All
paths resolve under the workspace root and results are bounded.
"""

import re
from pathlib import Path

from agentflow.infra import sandbox

WORKSPACE = Path(__file__).resolve().parents[4]
MAX_GREP_FILE_BYTES = 1_000_000
MAX_RESULTS = 200


def _resolve(path: str, root: Path | None = None) -> Path:
    return sandbox.resolve_workspace_path(path, root or WORKSPACE)


def list_dir(path: str, root: Path | None = None) -> list[dict]:
    """List the entries of a directory."""
    target = _resolve(path, root)
    if not target.is_dir():
        raise ValueError(f"Not a directory: {path}")
    return [{"name": entry.name, "type": "dir" if entry.is_dir() else "file"}
            for entry in sorted(target.iterdir())]


def glob(pattern: str, root: Path | None = None) -> list[str]:
    """Find workspace files matching a glob pattern."""
    base = (root or WORKSPACE).resolve()
    matches = sorted(base.glob(pattern))
    return [str(match.relative_to(base)) for match in matches[:MAX_RESULTS]
            if match.resolve().is_relative_to(base)]


def grep(pattern: str, path: str = ".", root: Path | None = None) -> list[dict]:
    """Search text files for a regular expression, returning file/line/text matches."""
    regex = re.compile(pattern)
    base = (root or WORKSPACE).resolve()
    target = _resolve(path, base)
    files = [target] if target.is_file() else (target.rglob("*") if target.is_dir() else [])
    hits = []
    for file in files:
        if not file.resolve().is_relative_to(base) or not file.is_file() or file.stat().st_size > MAX_GREP_FILE_BYTES:
            continue
        try:
            text = file.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        for index, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                try:
                    display = str(file.relative_to(base))
                except ValueError:
                    display = str(file)
                hits.append({"path": display, "line": index, "text": line[:200]})
                if len(hits) >= 100:
                    return hits
    return hits
