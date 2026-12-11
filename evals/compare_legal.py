#!/usr/bin/env python
"""法律垂类检索三档对比评测：纯 BM25 / 混合检索 / Deep Search。

复用 evals/rag_data/legal 下由 build_legal_corpus.py + rag_eval.py ingest 生成的库，
同一批 query、同一套 qrels（多正例）跑三档，输出 Hit@K / MRR / NDCG 与逐条明细。

  uv run python evals/compare_legal.py --queries 300 --k 10
  uv run python evals/compare_legal.py --queries 300 --k 10 --out evals/rag_data/legal/compare.json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

DATA = ROOT / "evals" / "rag_data" / "legal"


def metrics(results: list[list[str]], qrels: list[set[str]], k: int) -> dict:
    total = len(qrels)
    hits = {1: 0, 5: 0, 10: 0, 20: 0}
    rr_sum = ndcg_sum = 0.0
    for got, rel in zip(results, qrels):
        for kk in hits:
            if any(g in rel for g in got[:kk]):
                hits[kk] += 1
        rr = next((1.0 / (i + 1) for i, g in enumerate(got) if g in rel), 0.0)
        rr_sum += rr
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
    ap = argparse.ArgumentParser(description="法律垂类检索三档对比评测")
    ap.add_argument("--queries", type=int, default=300)
    ap.add_argument("--deep-queries", type=int, default=0, help="Deep Search 独立规模（模型调用慢），0=与 queries 相同")
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--out", default=str(DATA / "compare.json"))
    args = ap.parse_args()

    from agentflow.runtime import gateway  # noqa: F401  loads .env
    from agentflow.persistence import store
    from agentflow.retrieval import agentic, knowledge

    store.DB_PATH = DATA / "agentflow.sqlite3"
    store.init()

    queries = [json.loads(l) for l in (DATA / "queries.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    qrels: dict[str, list[str]] = json.loads((DATA / "qrels.json").read_text(encoding="utf-8"))
    # 只取有 qrels 且 qrels 命中的 query，按 id 排序保证三档一致
    pairs = [(q["id"], q["text"]) for q in queries if qrels.get(q["id"])]
    pairs = pairs[:args.queries]
    print(f"[compare] 法律垂类 queries={len(pairs)} k={args.k} corpus={DATA}", flush=True)

    modes = [
        ("bm25", "纯 BM25（FTS5 词法）"),
        ("hybrid", "混合（BM25+向量+RRF+Rerank）"),
        ("deep", "Deep Search（改写+充分性补检索）"),
    ]
    report: dict = {
        "dataset": "Hanno-Labs/legal-retrieval-pairs-v1 / indianstatute",
        "corpus_size": sum(1 for _ in (DATA / "passages.jsonl").open(encoding="utf-8")),
        "n_queries": len(pairs), "k": args.k, "modes": {},
    }
    results_cache: dict[str, list[list[str]]] = {}
    qrel_sets = [set(qrels[qid]) for qid, _ in pairs]

    orig_available = knowledge.embeddings_available
    try:
        for mode, label in modes:
            if mode == "bm25":
                knowledge.embeddings_available = lambda: False  # 关向量+Rerank
            else:
                knowledge.embeddings_available = orig_available
            t0 = time.time()
            got_all: list[list[str]] = []
            run_pairs = pairs[:args.deep_queries] if (mode == "deep" and args.deep_queries) else pairs
            for i, (qid, text) in enumerate(run_pairs, 1):
                if mode == "bm25":
                    res = knowledge.search(text, limit=args.k, clearance="public")
                elif mode == "hybrid":
                    res = knowledge.search(text, limit=args.k, clearance="public")
                else:
                    res = agentic.search_deep(text, limit=args.k, clearance="public")
                got_all.append([r["id"] for r in res])
                if i % 50 == 0:
                    print(f"  [{mode}] {i}/{len(pairs)}  {time.time()-t0:.1f}s", flush=True)
            results_cache[mode] = got_all
            mode_qrels = qrel_sets[:len(got_all)]
            m = metrics(got_all, mode_qrels, args.k)
            m["label"] = label
            m["elapsed_s"] = round(time.time() - t0, 1)
            report["modes"][mode] = m
            print(f"  [{mode}] {m}", flush=True)
    finally:
        knowledge.embeddings_available = orig_available

    # 逐条明细：hybrid 相对 bm25 的新增命中数，用于说明改进来源
    detail = []
    for idx, (qid, text) in enumerate(pairs):
        b, h = set(results_cache["bm25"][idx][:args.k]), set(results_cache["hybrid"][idx][:args.k])
        rel = qrel_sets[idx]
        new_hits = sorted((h - b) & rel)
        if new_hits:
            detail.append({"qid": qid, "query": text[:120], "hybrid_new_correct": new_hits})
    report["hybrid_only_wins"] = {"count": len(detail), "examples": detail[:8]}

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[compare] 报告写入 {out}", flush=True)


if __name__ == "__main__":
    main()
