"""Run 20 fixed task fixtures through the full AgentFlow workflow.

Mock mode verifies orchestration and scoring only. Live mode measures the configured model.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from agentflow import engine

from agentflow.persistence import store

from agentflow.retrieval import knowledge


def mock_model(case):
    def respond(prompt, on_delta=None, **_kwargs):
        # The engine forwards model_name/timeout kwargs to the model call; the
        # mock must accept them or every agent degrades with a TypeError.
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
    gold = set(case["gold_sources"])
    checks = {
        "completed": task["status"] == "completed",
        "answer_terms": all(term.casefold() in task["result"].casefold()
                            for term in case["expected_terms"]),
        "source_recall": gold <= retrieved,
        "citation_coverage": gold <= cited,
        "citation_precision": bool(cited) and cited <= set(case["documents"]),
        "plan_and_steps": bool(task["plan"]) and task["cursor"] == len(task["plan"])
                          and any(kind == "step_completed" for kind, _ in payloads),
        "agent_roles": {body.get("agent") for kind, body in payloads
                        if kind == "agent_completed"} >= {"researcher", "writer", "reviewer"},
        "no_degradation": not any(kind == "degraded" for kind, _ in payloads),
    }
    return {"id": case["id"], "pass": all(checks.values()), "checks": checks,
            "elapsed_seconds": round(elapsed, 3), "event_count": len(events),
            "status": task["status"], "result": task["result"][:1000],
            "mode": mode}


def run_case(case, mode):
    with tempfile.TemporaryDirectory() as folder:
        previous = store.DB_PATH
        store.DB_PATH = Path(folder) / "case.sqlite3"
        try:
            store.init()
            for name, body in case["documents"].items():
                knowledge.add_document(None, name, body.encode("utf-8"))
            started = time.perf_counter()
            with patch.object(engine, "launch", side_effect=engine._work):
                if mode == "mock":
                    with patch.object(engine, "model", side_effect=mock_model(case)):
                        task_id = engine.create(case["goal"])
                else:
                    task_id = engine.create(case["goal"])
            elapsed = time.perf_counter() - started
            task = store.task(task_id)
            events = store.rows("SELECT * FROM events WHERE task_id=? ORDER BY id", (task_id,))
            return evaluate(case, task, events, elapsed, mode)
        finally:
            store.DB_PATH = previous


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["mock", "live"], default="mock")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.mode == "live" and not os.getenv("AGENTFLOW_MODEL_API_KEY"):
        parser.error("Live evaluation requires AGENTFLOW_MODEL_API_KEY")
    cases = json.loads((ROOT / "evals" / "cases.json").read_text(encoding="utf-8"))
    results = [run_case(case, args.mode) for case in cases[:args.limit]]
    report = {"mode": args.mode,
              "measurement": "pipeline_contract_only" if args.mode == "mock" else "model_task_evaluation",
              "cases": len(results), "passed": sum(result["pass"] for result in results),
              "results": results}
    target = args.output or ROOT / "evals" / f"report-{args.mode}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{report['passed']}/{report['cases']} passed ({report['measurement']}); {target}")
    if report["passed"] != report["cases"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
