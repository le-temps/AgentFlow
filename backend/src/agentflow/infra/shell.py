"""Shell execution tool, ported from DSH `tool-bash` (reduced).

Foreground-only command execution with a timeout, bounded output, and a fixed
workspace working directory. DSH's background jobs, sandbox escalation modes,
and persistent shells are omitted; the tool is registered with the write
effect, so the existing approval gate must allow each invocation.
"""

import subprocess
from pathlib import Path

from agentflow.infra import sandbox

WORKSPACE = Path(__file__).resolve().parents[4]
DEFAULT_TIMEOUT_SECONDS = 30
MAX_OUTPUT_CHARS = 20_000


def run(command: str, timeout_seconds: int | None = None, workdir: str | None = None,
        workspace_root: Path | None = None) -> dict:
    if not command or not command.strip():
        raise ValueError("command must be a non-empty string")
    root = workspace_root or WORKSPACE
    cwd = sandbox.resolve_workspace_path(workdir, root) if workdir else root
    if not cwd.is_dir():
        raise ValueError(f"Not a directory: {cwd}")
    timeout = int(timeout_seconds or DEFAULT_TIMEOUT_SECONDS)
    try:
        result = subprocess.run(command, shell=True, cwd=str(cwd),
                                capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "stdout": "", "stderr": f"command timed out after {timeout}s",
                "timed_out": True}
    stdout = (result.stdout or "")[:MAX_OUTPUT_CHARS]
    stderr = (result.stderr or "")[:MAX_OUTPUT_CHARS]
    if len(result.stdout or "") > MAX_OUTPUT_CHARS:
        stdout += "\n…(truncated)"
    if len(result.stderr or "") > MAX_OUTPUT_CHARS:
        stderr += "\n…(truncated)"
    return {"exit_code": result.returncode, "stdout": stdout, "stderr": stderr, "timed_out": False}
