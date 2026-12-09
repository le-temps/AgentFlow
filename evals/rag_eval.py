#!/usr/bin/env python
"""Build a 万级 (tens-of-thousands) RAG test corpus and measure retrieval accuracy.

Downloads a subset of an open-source retrieval corpus (with relevance qrels),
bulk-ingests it into AgentFlow's hybrid store — each passage becomes its own
document + one chunk whose id equals the corpus passage id, so retrieved chunk ids
map 1:1 onto the qrels — then runs the queries and reports
Hit@K / Recall@K / MRR@K / NDCG@K.

Corpora (BeIR format, via `datasets`):
  trec-covid   English, ~171K passages, natural 万级 (~70MB download)
  msmarco      English, 8.8M passages -> subset with --passages 50000
  nfcorpus     English, ~3.6K passages (fast smoke test)

Run:
  uv add datasets
  uv run python evals/rag_eval.py build  --corpus trec-covid
  uv run python evals/rag_eval.py ingest --corpus trec-covid
  uv run python evals/rag_eval.py eval   --corpus trec-covid --k 10 [--deep] [--queries 200]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

DATA = ROOT / "evals" / "rag_data"


def corpus_path(corpus: str, kind: str) -> Path:
    return DATA / corpus / f"{kind}.jsonl"


def _load_jsonl(path: Path):
    if not path.exists():
        raise SystemExit(f"缺少 {path}，先运行 build/ingest")
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


# --------------------------------------------------------------------- build
def build(corpus: str, passages: int | None, queries: int | None, seed: int) -> None:
    try:
        import datasets
    except ImportError:
        raise SystemExit("先运行 `uv add datasets`") from None

    print(f"[build] corpus={corpus} passages={passages or 'all'} queries={queries or 'all'} ...")
    corpus_ds = datasets.load_dataset(f"BeIR/{corpus}", "corpus")
    query_ds = datasets.load_dataset(f"BeIR/{corpus}", "queries")
    qrel_ds = datasets.load_dataset(f"BeIR/{corpus}-qrels")

    corpus_iter = corpus_ds["corpus"] if "corpus" in corpus_ds else next(iter(corpus_ds.values()))
    query_iter = query_ds["test"] if "test" in query_ds else next(iter(query_ds.values()))
    qrel_iter = qrel_ds["test"] if "test" in qrel_ds else next(iter(qrel_ds.values()))

    if passages:
        corpus_iter = corpus_iter.shuffle(seed=seed).select(range(passages))
    if queries:
        query_iter = query_iter.shuffle(seed=seed).select(range(queries))

    DATA.joinpath(corpus).mkdir(parents=True, exist_ok=True)
    with corpus_path(corpus, "passages").open("w", encoding="utf-8") as f:
        for row in corpus_iter:
            f.write(json.dumps({"id": str(row["_id"]), "text": row["text"],
                                "title": row.get("title", "")}, ensure_ascii=False) + "\n")
    with corpus_path(corpus, "queries").open("w", encoding="utf-8") as f:
        for row in query_iter:
            f.write(json.dumps({"id": str(row["_id"]), "text": row["text"]}, ensure_ascii=False) + "\n")

    qrels: dict[str, list[str]] = {}
    for row in qrel_iter:
        qrels.setdefault(str(row["query-id"]), []).append(str(row["corpus-id"]))
    with corpus_path(corpus, "qrels").open("w", encoding="utf-8") as f:
        json.dump(qrels, f, ensure_ascii=False)
    print(f"[build] 完成 -> {DATA / corpus}")


# -------------------------------------------------------------------- ingest
def ingest(corpus: str, batch_embed: int = 128, batch_size: int = 1000) -> None:
    from agentflow.runtime import gateway  # noqa: F401  loads .env into os.environ
    from agentflow.persistence import store
    from agentflow.retrieval import knowledge

    store.DB_PATH = DATA / corpus / "agentflow.sqlite3"
    store.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    store.init()

    def insert_batch(batch: list[dict]) -> None:
        with store.db() as c:
            for p in batch:
                doc_id = store.new_id()
                c.execute("INSERT INTO documents(id,folder_id,name,body,access_level) VALUES(?,?,?,?,?)",
                          (doc_id, None, p["id"], p["text"], "public"))
                c.execute("INSERT INTO chunks(id,document_id,location,body,heading,start,end,body_seg) "
                          "VALUES(?,?,?,?,?,?,?,?)",
                          (p["id"], doc_id, "text, char 1", p["text"], p.get("title", ""),
                           0, len(p["text"]), knowledge.segment_text(p["text"])))

    path = corpus_path(corpus, "passages")
    total = 0
    batch: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            batch.append(json.loads(line))
            if len(batch) >= batch_size:
                insert_batch(batch)
                total += len(batch)
                batch = []
                print(f"[ingest] {total} ...", flush=True)
        if batch:
            insert_batch(batch)
            total += len(batch)

    if knowledge.embeddings_available():
        from agentflow.runtime import gateway
        from agentflow.retrieval import vector
        print(f"[ingest] 计算 embedding（批量 {batch_embed}）...")
        with path.open(encoding="utf-8") as f:
            ids, texts = [], []
            for line in f:
                p = json.loads(line)
                ids.append(p["id"])
                texts.append(p["text"])
                if len(ids) >= batch_embed:
                    _embed_batch(gateway, vector, store, ids, texts)
                    ids, texts = [], []
            if ids:
                _embed_batch(gateway, vector, store, ids, texts)
    else:
        print("[ingest] 无 API key，跳过向量，仅 BM25")
    print(f"[ingest] 完成：{total} docs + chunks 入库")


def _embed_batch(gateway, vector, store, ids, texts) -> None:
    vecs = gateway.embed(texts)
    with store.db() as c:
        for pid, vec in zip(ids, vecs):
            if vec:
                c.execute("INSERT INTO chunk_embeddings(chunk_id,dim,vector) VALUES(?,?,?)",
                          (pid, len(vec), vector.pack(vec)))


# ---------------------------------------------------------------------- eval
def evaluate(corpus: str, k: int, n_queries: int, deep: bool, clearance: str) -> None:
    from agentflow.runtime import gateway  # noqa: F401  loads .env into os.environ
    from agentflow.persistence import store
    from agentflow.retrieval import agentic, knowledge

    store.DB_PATH = DATA / corpus / "agentflow.sqlite3"
    store.init()
    queries = _load_jsonl(corpus_path(corpus, "queries"))
    qrels = json.loads(corpus_path(corpus, "qrels").read_text(encoding="utf-8"))
    if n_queries:
        queries = queries[:n_queries]

    total = 0
    hit = {1: 0, 5: 0, 10: 0, 20: 0}
    rr_sum = ndcg_sum = 0.0
    missing = 0

    for q in queries:
        rel = set(qrels.get(q["id"], []))
        if not rel:
            continue
        total += 1
        results = (agentic.search_deep(q["text"], limit=k, clearance=clearance) if deep
                   else knowledge.search(q["text"], limit=k, clearance=clearance))
        got = [r["id"] for r in results]
        # binary relevance vs qrels (passage id == chunk id)
        for kk in hit:
            if any(g in rel for g in got[:kk]):
                hit[kk] += 1
        rr = next((1.0 / (i + 1) for i, g in enumerate(got) if g in rel), 0.0)
        rr_sum += rr
        dcg = sum(1.0 / math.log2(i + 2) for i, g in enumerate(got) if g in rel)
        ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(rel), k)))
        ndcg_sum += (dcg / ideal) if ideal else 0.0
        if rr == 0.0:
            missing += 1

    if not total:
        raise SystemExit("没有带 qrels 的 query，检查 build 的 qrels split")
    print(f"[eval] corpus={corpus} queries={total} deep={deep} k={k}")
    print(f"  Hit@1  = {hit[1] / total:.4f}")
    print(f"  Hit@5  = {hit[5] / total:.4f}")
    print(f"  Hit@10 = {hit[10] / total:.4f}")
    print(f"  Hit@20 = {hit[20] / total:.4f}")
    print(f"  MRR@{k}  = {rr_sum / total:.4f}")
    print(f"  NDCG@{k} = {ndcg_sum / total:.4f}")
    print(f"  完全未命中: {missing}/{total}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="万级 RAG 评测集构建与准确性评测")
    ap.add_argument("cmd", choices=["build", "ingest", "eval"])
    ap.add_argument("--corpus", default="trec-covid")
    ap.add_argument("--passages", type=int, default=None, help="子集段落数（万级，如 50000）")
    ap.add_argument("--queries", type=int, default=None, help="评测用 query 数（含 qrels 的子集）")
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--deep", action="store_true", help="用 agentic search_deep 评测")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    if args.cmd == "build":
        build(args.corpus, args.passages, args.queries, args.seed)
    elif args.cmd == "ingest":
        ingest(args.corpus)
    else:
        evaluate(args.corpus, args.k, args.queries or 0, args.deep, "public")
