#!/usr/bin/env python
"""Generate a deterministic 万级 synthetic RAG corpus with qrels (offline).

Each passage carries a unique fact; queries come in two families:
  * exact   — reuses the fact's exact tokens (BM25 should hit).
  * semantic — swaps a synonym (e.g. 预算→经费), which lexical BM25 misses but
               dense retrieval should catch.

This exercises the full build/ingest/eval pipeline without any network download.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

DATA = Path(__file__).resolve().parent / "rag_data" / "synth"

PERSONS = ["张三", "李四", "王五", "赵六", "钱七"]
PROJECTS = ["阿尔法", "贝塔", "伽马", "德尔塔", "艾普西龙", "泽塔", "伊塔", "西塔"]


def gen(n_passages: int = 10000, n_queries: int = 1000, seed: int = 42) -> None:
    rng = random.Random(seed)
    DATA.mkdir(parents=True, exist_ok=True)

    passages = []
    for i in range(n_passages):
        name = f"{PROJECTS[i % len(PROJECTS)]}{i // len(PROJECTS) + 1}号"
        amount = rng.randint(1000, 999999)
        person = PERSONS[i % len(PERSONS)]
        months = rng.randint(1, 36)
        text = f"{name}的年度预算为{amount}元，由{person}负责，周期为{months}个月。"
        passages.append({"id": f"p{i}", "text": text, "title": name})

    queries = []
    qrels = {}
    for j in range(n_queries):
        i = rng.randrange(n_passages)
        name = f"{PROJECTS[i % len(PROJECTS)]}{i // len(PROJECTS) + 1}号"
        if j % 2 == 0:  # exact
            qtext = f"{name}的年度预算是多少"
        else:            # semantic (synonym)
            qtext = f"{name}的年度经费是多少"
        qid = f"q{j}"
        queries.append({"id": qid, "text": qtext})
        qrels[qid] = [f"p{i}"]

    (DATA / "passages.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in passages) + "\n", encoding="utf-8")
    (DATA / "queries.jsonl").write_text(
        "\n".join(json.dumps(q, ensure_ascii=False) for q in queries) + "\n", encoding="utf-8")
    (DATA / "qrels.jsonl").write_text(json.dumps(qrels, ensure_ascii=False), encoding="utf-8")
    print(f"[synth] 生成 {n_passages} passages / {n_queries} queries -> {DATA}")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--passages", type=int, default=10000)
    ap.add_argument("--queries", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    gen(a.passages, a.queries, a.seed)
