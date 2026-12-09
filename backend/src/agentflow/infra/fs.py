"""Filesystem tools, ported from DSH `fs` package.

Read-only discovery over the workspace: list_dir, glob, and grep. File read/write
is already covered by AgentFlow's `read_document`/`write_document` tools. All
paths resolve under the workspace root and results are bounded.

`grep_text` is a faithful reproduction of DSH's `grep` tool
(`@deepseek-ai/dsh-tool-fs-search`): ripgrep-backed, `Line N: <text>` grouped by
file, with ripgrep's default ignore semantics and DSH's caps and error codes.
"""

import fnmatch
import json
import re
import shutil
import subprocess
import time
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


# ---------------------------------------------------------------- DSH grep
# Faithful reproduction of DSH's `grep` tool (dsh-tool-fs-search/src/grep.ts).
# argv is `rg --no-config --json --regexp=<pattern> [--glob=<include>] [-- <path>]`
# with ripgrep's DEFAULT ignore semantics (respects .gitignore, skips hidden and
# VCS), so node_modules/.venv are skipped. Output is `Found N matches` plus
# matches grouped by file as `Line N: <text>`; caps and SEARCH_* codes match DSH.
GREP_MAX_MATCHES = 250
GREP_MAX_LINE_BYTES = 2000
GREP_MAX_RAW_BYTES = 20_000_000
GREP_TIMEOUT_MS = 30_000
_VCS_DIRS = {".git", ".hg", ".svn", ".bzr"}


class GrepError(ValueError):
    """A grep failure carrying a DSH SEARCH_* code in its message."""


def _validate_pattern(pattern: str) -> None:
    if not pattern:
        raise ValueError("pattern must be a non-empty string")


def _validate_include(include: str | None) -> str | None:
    if include is None or include == "":
        return None
    if include.strip() == "":
        raise ValueError("include must be a non-empty glob when given")
    if include.startswith("!"):
        raise ValueError('include must be a positive glob; negated patterns ("!...") are not supported')
    depth = 0
    for ch in include:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            raise ValueError("include must be one glob, not a comma-separated list (use {a,b} alternation)")
    return include


def _preview(line: str) -> str:
    """Bound one matched line to GREP_MAX_LINE_BYTES on a UTF-8 boundary."""
    data = line.encode("utf-8")
    if len(data) <= GREP_MAX_LINE_BYTES:
        return line
    return data[:GREP_MAX_LINE_BYTES].decode("utf-8", errors="ignore") + " (line truncated)"


def _rel(path: Path, base: Path) -> str | None:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return None


def _include_match(rel: Path, include: str) -> bool:
    # ripgrep glob semantics: a pattern without "/" matches the basename at any depth.
    if "/" in include or "\\" in include:
        return fnmatch.fnmatch(rel.as_posix(), include)
    return fnmatch.fnmatch(rel.name, include)


def grep_text(pattern: str, path: str | None = None, include: str | None = None,
              root: Path | None = None) -> str:
    """DSH ``grep``: search file contents with a ripgrep regular expression.

    Returns ``Found N matches`` plus matches grouped by file as ``Line N: <text>``.
    ``path`` is an optional file or directory (defaults to the workspace root);
    ``include`` is one positive glob filter. Bounded and timeout-guarded; failures
    carry DSH's SEARCH_* codes.
    """
    _validate_pattern(pattern)
    include = _validate_include(include)
    base = (root or WORKSPACE).resolve()
    target = base if (path is None or path.strip() in ("", ".")) else _resolve(path, base)
    rg = shutil.which("rg")
    if rg:
        try:
            return _grep_rg(rg, pattern, target, base, include)
        except GrepError:
            raise
        except Exception:
            pass  # unexpected subprocess failure → Python re fallback
    return _grep_re(pattern, target, base, include)


def _grep_rg(rg: str, pattern: str, target: Path, base: Path, include: str | None) -> str:
    argv = [rg, "--no-config", "--json", f"--regexp={pattern}"]
    if include:
        argv.append(f"--glob={include}")
    if target != base:
        argv += ["--", str(target)]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=GREP_TIMEOUT_MS / 1000,
                              cwd=str(base))
    except subprocess.TimeoutExpired:
        raise GrepError("SEARCH_ABORTED: grep timed out") from None
    if proc.returncode not in (0, 1):
        stderr = (proc.stderr.decode("utf-8", "replace") or "").strip()
        if re.search(r"regex parse error|error parsing glob", stderr, re.I):
            raise GrepError(f"SEARCH_INVALID_PATTERN: pattern rejected by ripgrep: {stderr[:300]}")
        raise GrepError(f"SEARCH_FAILED: grep search failed (exit {proc.returncode}): {stderr[:300]}")
    if len(proc.stdout) > GREP_MAX_RAW_BYTES:
        raise GrepError("SEARCH_RAW_OUTPUT_OVERFLOW: grep output exceeded the raw cap; narrow pattern, path, or include")
    return _format_matches(_iter_rg_matches(proc.stdout, base))


def _iter_rg_matches(raw: bytes, base: Path):
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") != "match":
            continue
        data = obj.get("data") or {}
        path_text = ((data.get("path") or {}).get("text") or "")
        rel = _rel(Path(path_text), base) or path_text
        lines = data.get("lines") or {}
        if isinstance(lines.get("text"), str):
            text = lines["text"].rstrip("\r\n")
        elif isinstance(lines.get("bytes"), str):
            text = "(line is not valid UTF-8)"
        else:
            continue
        yield rel, data.get("line_number"), _preview(text)


def _grep_re(pattern: str, target: Path, base: Path, include: str | None) -> str:
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise GrepError(f"SEARCH_INVALID_PATTERN: {exc}") from None

    def emit():
        started = time.perf_counter()
        for file in _walk_files(target, base, include):
            if time.perf_counter() - started > GREP_TIMEOUT_MS / 1000:
                raise GrepError("SEARCH_ABORTED: grep timed out")
            if file.stat().st_size > MAX_GREP_FILE_BYTES:
                continue
            try:
                text = file.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            rel = _rel(file, base) or str(file)
            for line_no, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    yield rel, line_no, _preview(line)

    return _format_matches(emit())


def _walk_files(target: Path, base: Path, include: str | None):
    if target.is_file():
        yield target
        return
    if not target.is_dir():
        return
    for path in sorted(target.rglob("*")):
        if not path.is_file():
            continue
        try:
            rel = path.resolve().relative_to(base.resolve())
        except ValueError:
            continue
        if any(part in _VCS_DIRS for part in rel.parts):
            continue
        if include and not _include_match(rel, include):
            continue
        yield path


def _format_matches(matches) -> str:
    groups: list[tuple[str, list]] = []
    index: dict[str, int] = {}
    shown = 0
    total = 0
    for rel, line_no, preview in matches:
        total += 1
        if shown < GREP_MAX_MATCHES:
            if rel not in index:
                index[rel] = len(groups)
                groups.append((rel, []))
            groups[index[rel]][1].append((line_no, preview))
            shown += 1
    if total == 0:
        return "No matches found"
    header = f"Found {shown} of {total} matches" if total > shown else \
        f"Found {total} {'match' if total == 1 else 'matches'}"
    body = "\n\n".join(
        f"{rel}\n" + "\n".join(f"Line {no}: {preview}" for no, preview in lines)
        for rel, lines in groups
    )
    out = f"{header}\n\n{body}"
    if total > shown:
        out += "\n\n(The complete result could not be saved; narrow pattern, path, or include to see more.)"
    return out
