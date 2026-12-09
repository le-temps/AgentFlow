"""Code-as-action execution, ported from smolagents `CodeAgent` (reduced).

Executes a model-written Python snippet in-process under a restricted builtins
allowlist (no `__import__`, `open`, `exec`, or `eval`), with a whitelist of safe
stdlib modules, stdout capture, and a cooperative daemon-thread timeout. The
timeout abandons the thread but cannot hard-kill same-process code, matching the
cooperative limits used elsewhere in AgentFlow.
"""

import builtins
import contextlib
import datetime
import io
import json
import math
import random
import re
import threading

SAFE_MODULES = {"math": math, "json": json, "re": re, "datetime": datetime, "random": random}
_MAX_OUTPUT_CHARS = 20_000
DEFAULT_TIMEOUT_SECONDS = 30

_ALLOWED_BUILTINS = {
    "abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter", "float",
    "int", "len", "list", "map", "max", "min", "pow", "print", "range", "reversed",
    "round", "set", "sorted", "str", "sum", "tuple", "zip",
}


def _safe_builtins() -> dict:
    return {name: getattr(builtins, name) for name in _ALLOWED_BUILTINS}


def _execute(code: str) -> dict:
    namespace = {"__builtins__": _safe_builtins(), **SAFE_MODULES}
    stdout = io.StringIO()
    result = None
    with contextlib.redirect_stdout(stdout):
        try:
            result = eval(code, namespace)  # single expression -> its value
        except SyntaxError:
            exec(code, namespace)  # statements -> side effects / print
    output = stdout.getvalue()
    if len(output) > _MAX_OUTPUT_CHARS:
        output = output[: _MAX_OUTPUT_CHARS] + "\n…(truncated)"
    return {"stdout": output, "result": repr(result) if result is not None else None}


def run(code: str, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS) -> dict:
    if not code or not code.strip():
        raise ValueError("code must be a non-empty string")
    holder = {}

    def target():
        try:
            holder["value"] = _execute(code)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller thread
            holder["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout=max(1, int(timeout_seconds)))
    if thread.is_alive():
        return {"stdout": "", "result": None, "timed_out": True}
    if "error" in holder:
        raise holder["error"]
    return holder.get("value", {"stdout": "", "result": None})
