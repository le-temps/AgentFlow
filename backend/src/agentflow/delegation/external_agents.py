"""One-shot, text-only adapters for installed coding-agent CLIs.

These providers are opt-in. They receive a standalone task in an isolated
workspace, run with read-only tools, and return only their final answer.
"""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]
WORKSPACES = ROOT / "data" / "external-agent-workspaces"
SCRUBBED_NAMES = {"AGENTFLOW_MODEL_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
SCRUBBED_SUFFIXES = ("_API_KEY", "_ACCESS_KEY", "_SECRET", "_TOKEN", "_PASSWORD")


def enabled_names() -> set[str]:
    value = os.getenv("AGENTFLOW_EXTERNAL_AGENTS", "")
    return {name.strip().lower() for name in value.split(",") if name.strip()}


def _clean_env() -> dict[str, str]:
    return {name: value for name, value in os.environ.items()
            if name.upper() not in SCRUBBED_NAMES
            and not name.upper().endswith(SCRUBBED_SUFFIXES)}


def _workspace(task_id: str) -> Path:
    if not task_id or not all(char in "0123456789abcdef" for char in task_id.lower()):
        raise ValueError("Invalid task ID for external agent workspace")
    WORKSPACES.mkdir(parents=True, exist_ok=True)
    path = (WORKSPACES / task_id).resolve()
    if not path.is_relative_to(WORKSPACES.resolve()):
        raise ValueError("External agent workspace escaped its root")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _codex_command() -> list[str] | None:
    found = shutil.which("codex")
    if not found:
        return None
    path = Path(found)
    if path.suffix.lower() == ".exe":
        return [str(path)]
    if path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
        script = path.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        node = shutil.which("node")
        if script.is_file() and node:
            return [node, str(script)]
    return None


def _claude_command() -> list[str] | None:
    found = shutil.which("claude")
    if not found:
        return None
    path = Path(found)
    if path.suffix.lower() == ".exe":
        return [str(path)]
    if path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
        native = path.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if native.is_file():
            return [str(native)]
    return None


def _npm_script_command(script_rel: str) -> list[str] | None:
    """Resolve an npm-global CLI to [node, script] (works without PATH)."""
    npm_root = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "npm" / "node_modules"
    script = npm_root / script_rel
    node = shutil.which("node")
    if script.is_file() and node:
        return [node, str(script)]
    return None


def _doubao_command() -> list[str] | None:
    return _npm_script_command("@bytedance/doubao-cli/scripts/run.cjs")


def _codebuddy_command() -> list[str] | None:
    return _npm_script_command("@tencent-ai/codebuddy-code/bin/codebuddy")


def _cli_env() -> dict[str, str]:
    """Cleaned env with the CLI homes redirected to a writable workspace dir
    (the user's HOME may be ACL-blocked, which breaks codex/claude temp dirs)."""
    homes = ROOT / "data" / "cli-homes"
    for name in ("codex", "claude", "doubao", "codebuddy", "tmp"):
        (homes / name).mkdir(parents=True, exist_ok=True)
    env = _clean_env()
    env["CODEX_HOME"] = str(homes / "codex")
    env["CLAUDE_CONFIG_DIR"] = str(homes / "claude")
    env["TEMP"] = str(homes / "tmp")
    env["TMP"] = str(homes / "tmp")
    return env


def available() -> dict[str, list[str]]:
    """Resolve fixed executables without starting them or touching account state."""
    candidates = {"codex": _codex_command(), "claude": _claude_command(),
                  "doubao": _doubao_command(), "codebuddy": _codebuddy_command()}
    return {name: argv for name, argv in candidates.items() if argv}


def run_codex(task_id: str, prompt: str, command: list[str] | None = None,
              timeout: int = 180, source_root: Path | None = None) -> str:
    if not prompt.strip():
        raise ValueError("External agent task must not be empty")
    argv = command or _codex_command()
    if not argv:
        raise RuntimeError("Codex CLI is not installed")
    workspace = _workspace(task_id)
    inspect_root = source_root.resolve() if source_root is not None else workspace
    if not inspect_root.is_dir():
        raise ValueError("External agent workspace does not exist")
    with tempfile.TemporaryDirectory(dir=workspace) as temp:
        answer_file = Path(temp) / "answer.txt"
        result = subprocess.run(
            [*argv, "exec", "--sandbox", "read-only", "--skip-git-repo-check",
             "--ephemeral", "-C", str(inspect_root), "--output-last-message", str(answer_file), "-"],
            input=prompt, capture_output=True, text=True, encoding="utf-8",
            cwd=inspect_root, env=_cli_env(), timeout=timeout, check=False, shell=False)
        if result.returncode != 0:
            raise RuntimeError(f"Codex exited with code {result.returncode}: {result.stderr[-1200:]}")
        if not answer_file.is_file():
            raise RuntimeError("Codex completed without a final answer file")
        answer = answer_file.read_text(encoding="utf-8").strip()
        if not answer:
            raise RuntimeError("Codex completed without a final answer")
        return answer


def run_claude(task_id: str, prompt: str, command: list[str] | None = None,
               timeout: int = 180, source_root: Path | None = None) -> str:
    if not prompt.strip():
        raise ValueError("External agent task must not be empty")
    argv = command or _claude_command()
    if not argv:
        raise RuntimeError("Claude Code CLI is not installed")
    workspace = _workspace(task_id)
    inspect_root = source_root.resolve() if source_root is not None else workspace
    if not inspect_root.is_dir():
        raise ValueError("External agent workspace does not exist")
    result = subprocess.run(
        [*argv, "-p", "--output-format", "json", "--permission-mode", "plan",
         "--tools", "Read,Glob,Grep", "--no-session-persistence"],
        input=prompt, capture_output=True, text=True, encoding="utf-8",
        cwd=inspect_root, env=_cli_env(), timeout=timeout, check=False, shell=False)
    if result.returncode != 0:
        raise RuntimeError(f"Claude Code exited with code {result.returncode}: {result.stderr[-1200:]}")
    try:
        response = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Claude Code returned invalid JSON") from exc
    if (response.get("type") != "result" or response.get("subtype") != "success"
            or response.get("is_error") or not str(response.get("result") or "").strip()):
        raise RuntimeError("Claude Code did not return a successful final answer")
    return response["result"].strip()


def run_doubao(task_id: str, prompt: str, command: list[str] | None = None,
               timeout: int = 300, source_root: Path | None = None) -> str:
    if not prompt.strip():
        raise ValueError("External agent task must not be empty")
    argv = command or _doubao_command()
    if not argv:
        raise RuntimeError("Doubao CLI is not installed")
    workspace = _workspace(task_id)
    inspect_root = source_root.resolve() if source_root is not None else workspace
    result = subprocess.run(
        [*argv, "-p", prompt, "-C", str(inspect_root)],
        capture_output=True, text=True, encoding="utf-8",
        cwd=inspect_root, env=_cli_env(), timeout=timeout, check=False, shell=False)
    if result.returncode != 0:
        raise RuntimeError(f"Doubao exited with code {result.returncode}: {result.stderr[-1200:]}")
    answer = (result.stdout or "").strip()
    if not answer:
        raise RuntimeError("Doubao completed without a final answer")
    return answer


def run_codebuddy(task_id: str, prompt: str, command: list[str] | None = None,
                  timeout: int = 300, source_root: Path | None = None) -> str:
    if not prompt.strip():
        raise ValueError("External agent task must not be empty")
    argv = command or _codebuddy_command()
    if not argv:
        raise RuntimeError("CodeBuddy CLI is not installed")
    workspace = _workspace(task_id)
    inspect_root = source_root.resolve() if source_root is not None else workspace
    result = subprocess.run(
        [*argv, "-p", prompt, "--output-format", "text", "--permission-mode", "bypassPermissions"],
        capture_output=True, text=True, encoding="utf-8",
        cwd=inspect_root, env=_cli_env(), timeout=timeout, check=False, shell=False)
    if result.returncode != 0:
        raise RuntimeError(f"CodeBuddy exited with code {result.returncode}: {result.stderr[-1200:]}")
    answer = (result.stdout or "").strip()
    if not answer:
        raise RuntimeError("CodeBuddy completed without a final answer")
    return answer
