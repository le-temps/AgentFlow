#!/usr/bin/env python
"""法律垂类「丰富功能」现场演示：用真实导入的库逐项验证模块设计。

覆盖：混合检索 + retrieval_stage Trace / 跨法条冲突检测 / 逐句 claim 校验 /
稳定引用解析 / 权限分级过滤。输出可复核 JSON：evals/rag_data/legal/features.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))
DATA = ROOT / "evals" / "rag_data" / "legal"


def main() -> None:
    from agentflow.runtime import gateway  # noqa: F401
    from agentflow.persistence import store
    from agentflow.retrieval import knowledge, agentic, conflicts, citations, trace

    store.DB_PATH = DATA / "agentflow.sqlite3"
    store.init()
    report: dict = {}

    # ---- 1) 混合检索 + 全阶段 trace ----
    events: list[dict] = []
    def sink(stage: str, payload: dict):
        events.append({"stage": stage, "payload": payload})
    token = trace.install(sink)
    try:
        hits = knowledge.search("house trespass having made preparation for causing hurt",
                                limit=5, clearance="public")
    finally:
        trace.reset(token)
    report["hybrid_search"] = {
        "query": "house trespass having made preparation for causing hurt",
        "top5": [{"id": h["id"], "document": h.get("document"), "location": h.get("location")} for h in hits],
        "stage_events": [{"stage": e["stage"], "count": e["payload"].get("count")}
                         for e in events],
    }

    # ---- 2) 跨法条冲突检测：构造两条共享主题但数值/版本不同的证据 ----
    conflict_hits = [
        {"document": "Indian Penal Code 1860", "document_id": "doc-A", "location": "Section 452",
         "body": "Section 452 houses trespass punishment imprisonment for 3 years and fine."},
        {"document": "Indian Penal Code Amendment 2013", "document_id": "doc-B", "location": "Section 452",
         "body": "Section 452 house trespass punishment imprisonment for 7 years and fine."},
    ]
    found = conflicts.detect(conflict_hits)
    report["conflict_detection"] = {
        "input_documents": 2, "conflicts_found": len(found),
        "sample": found[:2], "prompt_hint": conflicts.format_for_prompt(found)[:400],
    }

    # ---- 3) 逐句 claim↔evidence 校验：真引用 + 错数字 ----
    cited_hits = [{"document": "Indian Penal Code", "document_id": "doc-A",
                   "location": "text, char 1",
                   "body": "Section 452: Whoever commits house-trespass shall be punished with imprisonment for three years and fine."}]
    text = ("The imprisonment term under Section 452 is three years。[Indian Penal Code, text, char 1] "
            "The same section sets the term at nine years。[Indian Penal Code, text, char 1]")
    verdict = citations.verify(text, cited_hits)
    report["claim_verification"] = {
        "checked": verdict["checked"], "supported": verdict["supported"],
        "supported_ratio": verdict["supported_ratio"],
        "claims": [{"claim": c["claim"], "supported": c["supported"], "score": c["score"]}
                   for c in verdict["claims"]],
    }

    # ---- 4) 权限分级过滤：public vs secret 上限 ----
    hit_public = knowledge.search("house trespass", limit=5, clearance="public")
    report["clearance_filter"] = {
        "public_top": len(hit_public),
        "all_documents_public": all(h.get("access_level", "public") == "public" for h in hit_public),
        "note": "SQL 层按 access_level 预过滤；机密/绝密文档对低权限任务不可见",
    }

    out = DATA / "features.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2)[:4000])
    print(f"\n[feature_demo] 写入 {out}")


if __name__ == "__main__":
    main()
