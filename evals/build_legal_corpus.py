#!/usr/bin/env python
"""把 Hanno-Labs/legal-retrieval-pairs-v1 转成 BeIR 格式的检索评测集。

规则：
  - positive（法条）作为 passage，按内容 hash 去重并稳定编号 p0,p1...；
  - query 按内容 hash 去重并稳定编号 q0,q1...；
  - qrels 按 query 聚合所有相关 positive（多正例），写 qrels.json + qrels.jsonl；
  - 可选 --max-passages / --max-queries 抽样，便于快速冒烟。

输出目录：evals/rag_data/legal
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evals" / "rag_data" / "legal"
RAW = OUT / "raw"


def hid(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def build(source: str, max_passages: int | None, max_queries: int | None) -> None:
    rows = pq.read_table(RAW / f"{source}.parquet").to_pylist()
    rows = [r for r in rows if r.get("query") and r.get("positive")]

    # hash -> 原文，取全量后按 hash 排序，保证多次 build 编号一致
    pos_map: dict[str, str] = {}
    qry_map: dict[str, str] = {}
    for r in rows:
        pos_map.setdefault(hid(r["positive"]), r["positive"])
        qry_map.setdefault(hid(r["query"]), r["query"])

    pos_hashes = sorted(pos_map)
    qry_hashes = sorted(qry_map)
    if max_passages:
        pos_hashes = pos_hashes[:max_passages]
    if max_queries:
        qry_hashes = qry_hashes[:max_queries]
    pos_hash_set, qry_hash_set = set(pos_hashes), set(qry_hashes)

    ph_to_pid = {h: f"p{i}" for i, h in enumerate(pos_hashes)}
    qh_to_qid = {h: f"q{i}" for i, h in enumerate(qry_hashes)}

    # qrels: 一个 query 可能对应多个相关法条
    qrels: dict[str, list[str]] = {}
    for r in rows:
        ph, qh = hid(r["positive"]), hid(r["query"])
        if ph in pos_hash_set and qh in qry_hash_set:
            qrels.setdefault(qh, []).append(ph)

    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "passages.jsonl").open("w", encoding="utf-8") as f:
        for h in pos_hashes:
            f.write(json.dumps({"id": ph_to_pid[h], "text": pos_map[h], "title": ""}, ensure_ascii=False) + "\n")
    with (OUT / "queries.jsonl").open("w", encoding="utf-8") as f:
        for h in qry_hashes:
            f.write(json.dumps({"id": qh_to_qid[h], "text": qry_map[h]}, ensure_ascii=False) + "\n")
    qrels_out = {qh_to_qid[qh]: sorted({ph_to_pid[ph] for ph in set(ps)})
                 for qh, ps in qrels.items()}
    (OUT / "qrels.json").write_text(json.dumps(qrels_out, ensure_ascii=False), encoding="utf-8")
    with (OUT / "qrels.jsonl").open("w", encoding="utf-8") as f:
        for qid, rel in qrels_out.items():
            f.write(json.dumps({"qid": qid, "pids": rel}, ensure_ascii=False) + "\n")

    avg = sum(len(v) for v in qrels_out.values()) / max(len(qrels_out), 1)
    print(f"[build-legal] source={source} passages={len(pos_hashes)} queries={len(qry_hashes)} "
          f"qrels={len(qrels_out)} avg_rel={avg:.2f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="构建法律垂类检索评测集")
    ap.add_argument("--source", default="indianstatute")
    ap.add_argument("--max-passages", type=int, default=None)
    ap.add_argument("--max-queries", type=int, default=None)
    args = ap.parse_args()
    build(args.source, args.max_passages, args.max_queries)
