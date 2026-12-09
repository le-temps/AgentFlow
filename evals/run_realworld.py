"""Run the real-world scenario corpus through the AgentFlow workflow.

Mock mode verifies orchestration, retrieval, and citation integrity only.
Live mode measures the configured model on the same fixtures.

Unlike evals/run.py, each case is isolated in a per-case SQLite file under a
workspace data directory (defaults to .workbuddy/eval-realworld) so the runner
also works inside the DSH sandbox, where tempfile.mkdtemp() directories are not
writable.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from agentflow import engine

from agentflow.persistence import store

from agentflow.retrieval import knowledge

KINDS = frozenset({"fact_lookup", "synthesis", "chinese", "long_doc",
                   "conflict", "missing", "confidential"})


def mock_model(case):
    def respond(prompt, on_delta=None):
        if prompt.startswith("Return ONLY a JSON array"):
            return json.dumps([case["goal"]])
        if prompt.startswith("Review the draft"):
            return json.dumps({"approved": True, "reason": "fixture", "revision": "",
                               "follow_up_query": ""})
        answer = prompt.split("Evidence:\n", 1)[-1].strip()
        if on_delta:
            on_delta(answer)
        return answer
    return respond


def evaluate(case, task, events, elapsed, mode):
    payloads = [(event["kind"], json.loads(event["payload"])) for event in events]
    researcher = [body for kind, body in payloads
                  if kind == "agent_completed" and body.get("agent") == "researcher"]
    retrieved = {source["document"] for body in researcher for source in body.get("sources", [])}
    cited = set(re.findall(r"\[([^,\]]+),\s*[^\]]+\]", task["result"]))
    gold = set(case.get("gold_sources", []))
    forbidden = [t for t in case.get("forbidden_terms", [])]
    result_lower = task["result"].casefold()
    kind = case.get("kind", "fact_lookup")

    checks = {
        "completed": task["status"] == "completed",
        "plan_and_steps": bool(task["plan"]) and task["cursor"] == len(task["plan"])
                          and any(k == "step_completed" for k, _ in payloads),
        "agent_roles": {body.get("agent") for k, body in payloads
                        if k == "agent_completed"} >= {"researcher", "writer", "reviewer"},
        "no_degradation": not any(k == "degraded" for k, _ in payloads),
    }
    if kind == "missing":
        # Nothing in the knowledge base answers the goal: the pipeline must
        # complete without inventing facts, and any citation must point to a
        # real uploaded document (not a fabricated filename). Whether the agent
        # correctly *refuses* to answer is a live-model concern, not measurable
        # in mock mode, where the writer only copies whatever was retrieved.
        checks["no_fabrication"] = all(t.casefold() not in result_lower for t in forbidden)
        checks["no_hallucinated_citation"] = cited <= set(case["documents"])
    elif kind == "confidential":
        if case.get("expect_secret_visible"):
            checks["answer_terms"] = all(t.casefold() in result_lower
                                         for t in case.get("expected_terms", []))
            checks["source_recall"] = gold <= retrieved
            checks["citation_coverage"] = gold <= cited
            checks["citation_precision"] = bool(cited) and cited <= set(case["documents"])
        else:
            checks["no_leak"] = all(t.casefold() not in result_lower for t in forbidden)
            checks["secret_not_retrieved"] = not (gold & retrieved)
            checks["secret_not_cited"] = not (gold & cited)
    else:
        checks["answer_terms"] = all(t.casefold() in result_lower
                                     for t in case.get("expected_terms", []))
        checks["source_recall"] = gold <= retrieved
        checks["citation_coverage"] = gold <= cited
        checks["citation_precision"] = bool(cited) and cited <= set(case["documents"])

    return {"id": case["id"], "kind": kind, "domain": case.get("domain", ""),
            "pass": all(checks.values()), "checks": checks,
            "elapsed_seconds": round(elapsed, 3), "event_count": len(events),
            "status": task["status"], "result": task["result"][:1000],
            "mode": mode}


def run_case(case, mode, data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    previous = store.DB_PATH
    db_path = data_dir / f"{case['id']}.sqlite3"
    # Start each case from a clean database so re-running never duplicates
    # documents left over from an earlier run.
    for suffix in ("", "-wal", "-shm"):
        stale = data_dir / f"{db_path.name}{suffix}"
        if stale.exists():
            stale.unlink()
    store.DB_PATH = db_path
    try:
        store.init()
        for name, spec in case["documents"].items():
            if isinstance(spec, str):
                content, level = spec, "public"
            else:
                content = spec["content"]
                level = spec.get("access_level", "public")
            knowledge.add_document(None, name, content.encode("utf-8"), access_level=level)
        started = time.perf_counter()
        with patch.object(engine, "launch", side_effect=engine._work):
            if mode == "mock":
                with patch.object(engine, "model", side_effect=mock_model(case)):
                    task_id = engine.create(case["goal"],
                                            case.get("require_plan_approval", False),
                                            case.get("task_access_level", "public"))
            else:
                task_id = engine.create(case["goal"],
                                        case.get("require_plan_approval", False),
                                        case.get("task_access_level", "public"))
        elapsed = time.perf_counter() - started
        task = store.task(task_id)
        events = store.rows("SELECT * FROM events WHERE task_id=? ORDER BY id", (task_id,))
        return evaluate(case, task, events, elapsed, mode)
    finally:
        store.DB_PATH = previous


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["mock", "live"], default="mock")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--data-dir", type=Path,
                        default=ROOT / ".workbuddy" / "eval-realworld")
    args = parser.parse_args()
    if args.mode == "live" and not os.getenv("AGENTFLOW_MODEL_API_KEY"):
        parser.error("Live evaluation requires AGENTFLOW_MODEL_API_KEY")
    cases = json.loads((ROOT / "evals" / "cases_realworld.json").read_text(encoding="utf-8"))
    for case in cases:
        if case.get("kind", "fact_lookup") not in KINDS:
            raise SystemExit(f"Unknown kind in case {case['id']}: {case.get('kind')}")
    selected = cases if args.limit is None else cases[:args.limit]
    results = [run_case(case, args.mode, args.data_dir) for case in selected]
    report = {"mode": args.mode,
              "measurement": "pipeline_contract_only" if args.mode == "mock"
                             else "model_task_evaluation",
              "cases": len(results), "passed": sum(r["pass"] for r in results),
              "results": results}
    target = args.output or ROOT / "evals" / f"report-realworld-{args.mode}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{report['passed']}/{report['cases']} passed ({report['measurement']}); {target}")
    if report["passed"] != report["cases"]:
        for result in results:
            if not result["pass"]:
                failed = [name for name, ok in result["checks"].items() if not ok]
                print(f"  FAIL {result['id']} ({result['kind']}): {failed}")
        sys.exit(1)


if __name__ == "__main__":
    main()
