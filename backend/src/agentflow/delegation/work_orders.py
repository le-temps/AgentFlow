"""Evidence-bearing, read-only specialist work orders.

A submitted result is a worker claim. The parent still owns acceptance and any
workspace write; this module only verifies that cited local evidence was read.
"""

import hashlib
import json
from pathlib import Path

from agentflow.infra import fs, sandbox, skill_catalog

from agentflow.runtime import python_harness


MAX_FILE_BYTES = 1_000_000


def _scopes(root: Path, inputs: list[str]) -> list[Path]:
    if (not isinstance(inputs, list) or not inputs
            or not all(isinstance(path, str) and path.strip() for path in inputs)):
        raise ValueError("A work order needs at least one non-empty input path")
    scopes = [sandbox.resolve_workspace_path(path, root) for path in inputs]
    if any(not path.exists() for path in scopes):
        raise ValueError("A work order input path does not exist")
    return scopes


def _in_scope(path: Path, scopes: list[Path]) -> bool:
    return any(path == scope or (scope.is_dir() and path.is_relative_to(scope))
               for scope in scopes)


def run(profile, order: dict, gateway, root: Path, emit=lambda *_a, **_k: None) -> dict:
    """Give one specialist scoped reads, then validate its evidence references."""
    root = root.resolve()
    task = str(order.get("task") or "").strip()
    acceptance = order.get("acceptance")
    if not task or not isinstance(acceptance, list) or not acceptance or not all(
            isinstance(rule, str) and rule.strip() for rule in acceptance):
        raise ValueError("A work order needs a task and concrete acceptance criteria")
    scopes = _scopes(root, order.get("inputs") or [])
    method_name = order.get("method")
    method = skill_catalog.read_for_workspace(method_name, root) if method_name else None
    method_root = Path(method["resource_base"]).resolve() if method else None
    method_digest = (hashlib.sha256(method["instructions"].encode("utf-8")).hexdigest()
                     if method else None)
    observed: dict[str, dict] = {}
    registry = python_harness.ToolRegistry()

    def read_file(args):
        path = sandbox.resolve_workspace_path(args["path"], root)
        if not _in_scope(path, scopes) or not path.is_file():
            raise PermissionError("File is outside the work order inputs")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("File exceeds the work order read limit")
        data = path.read_bytes()
        content = data.decode("utf-8", errors="replace")
        relative = path.relative_to(root).as_posix()
        observed[relative] = {"path": relative, "sha256": hashlib.sha256(data).hexdigest()}
        return {"path": relative, "content": content}

    def grep(args):
        path = sandbox.resolve_workspace_path(args["path"], root)
        if not _in_scope(path, scopes):
            raise PermissionError("Search is outside the work order inputs")
        hits = fs.grep(args["pattern"], str(path), root)
        scoped_hits = []
        for hit in hits:
            found = sandbox.resolve_workspace_path(hit["path"], root)
            if not _in_scope(found, scopes):
                continue
            relative = found.relative_to(root).as_posix()
            observed[relative] = {"path": relative, "sha256": hashlib.sha256(found.read_bytes()).hexdigest()}
            scoped_hits.append(hit)
        return scoped_hits

    registry.register(python_harness.Tool(
        "read_file", "Read one text file within the work order inputs",
        {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"], "additionalProperties": False}, read_file))
    registry.register(python_harness.Tool(
        "grep", "Search for a regular expression within a work order input",
        {"type": "object", "properties": {"path": {"type": "string"}, "pattern": {"type": "string"}},
         "required": ["path", "pattern"], "additionalProperties": False}, grep))
    if method_root:
        def read_method_resource(args):
            path = (method_root / args["path"]).resolve()
            if not path.is_relative_to(method_root) or not path.is_file():
                raise PermissionError("Method resource is outside the selected skill")
            if path.stat().st_size > MAX_FILE_BYTES:
                raise ValueError("Method resource exceeds the read limit")
            return {"path": args["path"], "content": path.read_text(encoding="utf-8")}

        registry.register(python_harness.Tool(
            "read_method_resource", "Read one reference file from the selected skill",
            {"type": "object", "properties": {"path": {"type": "string"}},
             "required": ["path"], "additionalProperties": False}, read_method_resource))
    instruction = (
        f"You are {profile.title}. {profile.instructions}\n"
        "You can inspect only the supplied input paths. Do not claim to edit files or run tests. "
        "Return ONLY JSON with status ('submitted' or 'blocked'), summary (string), "
        "evidence_paths (array of paths you actually read), checks (array of objects with "
        "criterion and observation strings), and open_issues (array of strings). "
        "Submitted means ready for the parent to verify, not accepted or completed."
    )
    if method:
        instruction += (f"\nSelected method {method_name} (SHA-256 {method_digest}):\n"
                        + method["instructions"])
    prompt = json.dumps({"task": task, "inputs": order["inputs"], "acceptance": acceptance},
                        ensure_ascii=False)
    answer = python_harness.run_turn([{"role": "user", "body": prompt}], registry, emit,
                                     gateway=gateway, max_steps=6, context=instruction)
    try:
        result = json.loads(answer)
    except json.JSONDecodeError as exc:
        raise ValueError("Specialist returned invalid JSON") from exc
    if not isinstance(result, dict) or result.get("status") not in {"submitted", "blocked"}:
        raise ValueError("Specialist returned an invalid status")
    if not isinstance(result.get("summary"), str) or not result["summary"].strip():
        raise ValueError("Specialist returned no summary")
    paths = result.get("evidence_paths")
    checks = result.get("checks")
    issues = result.get("open_issues")
    if (not isinstance(paths, list) or not all(isinstance(path, str) for path in paths)
            or not isinstance(checks, list) or not isinstance(issues, list)):
        raise ValueError("Specialist returned an invalid evidence or check list")
    if (not all(isinstance(check, dict) and check.get("criterion") in acceptance
                and isinstance(check.get("observation"), str) and check["observation"].strip()
                for check in checks)
            or not all(isinstance(issue, str) for issue in issues)):
        raise ValueError("Specialist returned invalid acceptance checks")
    paths = [Path(path).as_posix() for path in paths]
    if any(path not in observed for path in paths):
        raise ValueError("Specialist cited a file it did not read")
    if result["status"] == "submitted" and not paths:
        raise ValueError("Submitted work must cite inspected input evidence")
    if result["status"] == "submitted" and {check["criterion"] for check in checks} != set(acceptance):
        raise ValueError("Submitted work must address every acceptance criterion")
    return {"agent": profile.name, "status": result["status"], "summary": result["summary"],
            "evidence": [observed[path] for path in dict.fromkeys(paths)],
            "checks": checks, "open_issues": issues, "acceptance": acceptance,
            "method": {"name": method_name, "sha256": method_digest} if method else None}
