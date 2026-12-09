"""Workspace path confinement (DSH `sandbox` package, reduced).

AgentFlow is a single Windows process, so DSH's OS-level backends (bwrap/
Landlock/Seatbelt) do not apply. The practical sandbox here is two layers:
the tool `effect`/approval gate (read by default, write requires approval) and
this workspace path confinement, which rejects any path that resolves outside
the workspace root.
"""

from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[3]


def resolve_workspace_path(path: str, root: Path | None = None) -> Path:
    """Resolve a path and require it to stay within the workspace root."""
    base = (root or WORKSPACE).resolve()
    target = Path(path)
    if not target.is_absolute():
        target = base / target
    resolved = target.resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        raise PermissionError(f"Path is outside the workspace: {path}") from None
    return resolved


def is_within_workspace(path: str | Path) -> bool:
    """Whether a path resolves inside the workspace root."""
    try:
        resolve_workspace_path(str(path))
        return True
    except (PermissionError, OSError):
        return False
