#!/usr/bin/env python
"""法律垂类检索对比——干净口径版。

原 compare_legal.py 直接取 qrels 前 N 条，其中约 36% 是判决书抬头/案号
（只有法院名和案号，不含案件事实），任何检索系统都无法从抬头推出所引法条,
系统性压低指标。本脚本过滤这类噪声 query，只保留有实质主题的查询后再做
BM25 / 混合检索对比，并同时输出"全量"与"干净"两组指标以便对照。

  .venv/Scripts/python.exe evals/compare_legal_clean.py --queries 300 --k 10
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))
DATA = ROOT / "evals" / "rag_data" / "legal"

# 判决书抬头/案号特征：出现在 query 任意位置即判为噪声
NOISE = re.compile(
    r"COURT OF JUDICATURE|HIGH COURT AT|"
    r"Criminal (Miscellaneous|Appeal|Revision) No|"
    r"Cr\.?\s*Misc\.?|Writ Petition|Original Petition|"
    r"^\s*[\d\s./\-–—()]+\s*$",
    re.I,
)


def is_noise(text: str) -> bool:
    return bool(NOISE.search(text)) or len(text.strip()) < 40


def metrics(results: list[list[str]], qrels: list[set[str]], k: int) -> dict:
    total = len(qrels)
    if not total:
        return {"queries": 0}
    hits = {1: 0, 5: 0, 10: 0, 20: 0}
    rr_sum = ndcg_sum = 0.0
    for got, rel in zip(results, qrels):
        for kk in hits:
            if any(g in rel for g in got[:kk]):
                hits[kk] += 1
        rr_sum += next((1.0 / (i + 1) for i, g in enumerate(got) if g in rel), 0.0)
        ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(rel), k)))
        dcg = sum(1.0 / math.log2(i + 2) for i, g in enumerate(got[:k]) if g in rel)
        ndcg_sum += (dcg / ideal) if ideal else 0.0
    return {
        "queries": total,
        "Hit@1": round(hits[1] / total, 4),
        "Hit@5": round(hits[5] / total, 4),
        "Hit@10": round(hits[10] / total, 4),
        "Hit@20": round(hits[20] / total, 4),
        f"MRR@{k}": round(rr_sum / total, 4),
        f"NDCG@{k}": round(ndcg_sum / total, 4),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="法律检索干净口径评测")
    ap.add_argument("--queries", type=int, default=300)
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--groups", default="clean,noisy", help="逗号分隔：clean,noisy")
    ap.add_argument("--out", default=str(DATA / "compare_clean.json"))
    args = ap.parse_args()

    from agentflow.runtime import gateway  # noqa: F401
    from agentflow.persistence import store
    from agentflow.retrieval import knowledge

    store.DB_PATH = DATA / "agentflow.sqlite3"
    store.init()

    queries = [json.loads(l) for l in (DATA / "queries.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    qrels = json.loads((DATA / "qrels.json").read_text(encoding="utf-8"))
    all_with_rel = [(q["id"], q["text"]) for q in queries if qrels.get(q["id"])]

    clean = [(qid, t) for qid, t in all_with_rel if not is_noise(t)][:args.queries]
    noisy = [(qid, t) for qid, t in all_with_rel if is_noise(t)][:args.queries]
    print(f"[clean] 干净 query={len(clean)}  噪声 query={len(noisy)}  k={args.k}", flush=True)

    out: dict = {
        "dataset": "Hanno-Labs/legal-retrieval-pairs-v1 / indianstatute",
        "note": "噪声=判决书抬头/案号，无案件事实，无法从文本推出所引法条",
        "k": args.k,
        "groups": {},
    }
    orig = knowledge.embeddings_available
    for group, pairs in (("clean", clean), ("noisy", noisy)):
        out["groups"][group] = {"sample": pairs[:3], "modes": {}}
        for mode in ("bm25", "hybrid"):
            knowledge.embeddings_available = (lambda: False) if mode == "bm25" else orig
            t0 = time.time()
            got = [[r["id"] for r in knowledge.search(t, limit=args.k, clearance="public")] for _, t in pairs]
            rel = [set(qrels[qid]) for qid, _ in pairs]
            m = metrics(got, rel, args.k)
            m["elapsed_s"] = round(time.time() - t0, 1)
            out["groups"][group]["modes"][mode] = m
            print(f"  [{group}/{mode}] {m}", flush=True)
    knowledge.embeddings_available = orig

    p = Path(args.out)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[clean] 报告写入 {p}", flush=True)


if __name__ == "__main__":
    main()
