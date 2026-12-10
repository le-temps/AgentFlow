# -*- coding: utf-8 -*-
"""Inspect the SQLite knowledge base: documents, chunks, and the vector store.

Usage:  .venv/Scripts/python.exe scripts/inspect_vector_store.py
        （可选传 --db <path> 指定其它库）
"""
import argparse
import sqlite3
from pathlib import Path

import numpy as np


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/agentflow.sqlite3")
    ap.add_argument("--vecs", type=int, default=5, help="每个向量显示前几个分量")
    args = ap.parse_args()

    db = Path(args.db)
    if not db.is_file():
        print(f"not found: {db}")
        return
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = []

    def emit(s=""):
        out.append(s)

    docs = con.execute(
        "SELECT d.id, d.name, d.access_level, length(d.body) AS bytes, "
        "(SELECT COUNT(*) FROM chunks c WHERE c.document_id=d.id) AS chunks, "
        "(SELECT COUNT(*) FROM chunk_embeddings e JOIN chunks c ON c.id=e.chunk_id "
        " WHERE c.document_id=d.id) AS vecs "
        "FROM documents d ORDER BY d.name"
    ).fetchall()
    emit(f"=== 文档 documents（{len(docs)}）===")
    for r in docs:
        emit(f"  {r['name']:40} [{r['access_level']:6}] {r['bytes']:>8}B  chunks={r['chunks']}  vectors={r['vecs']}")

    chunks = con.execute(
        "SELECT d.name, c.location, substr(c.body, 1, 60) AS preview, c.start "
        "FROM chunks c JOIN documents d ON d.id=c.document_id "
        "ORDER BY d.name, c.start LIMIT 20"
    ).fetchall()
    emit(f"\n=== 片段 chunks（前 {len(chunks)}）===")
    for r in chunks:
        emit(f"  [{r['name']}] {r['location']:24} {r['preview']}")

    vecs = con.execute(
        "SELECT e.chunk_id, e.dim, e.vector, d.name, c.location, substr(c.body,1,40) AS preview "
        "FROM chunk_embeddings e "
        "JOIN chunks c ON c.id=e.chunk_id "
        "JOIN documents d ON d.id=c.document_id "
        "ORDER BY d.name, c.start LIMIT 10"
    ).fetchall()
    emit(f"\n=== 向量库 chunk_embeddings（前 {len(vecs)}）===")
    if not vecs:
        emit("  （空 —— 说明尚未生成 embedding，检索会退化为纯 BM25 词法，无语义检索）")
    for r in vecs:
        values = np.frombuffer(r["vector"], dtype=np.float32)
        head = " ".join(f"{v:.4f}" for v in values[: args.vecs])
        emit(f"  [{r['name']}] {r['location']:24} dim={r['dim']:4} vec=[{head} ...]")
        emit(f"       ↳ {r['preview']}")

    con.close()
    Path("scripts/vector_store_dump.txt").write_text("\n".join(out), encoding="utf-8")
    total_vecs = sum(r["vecs"] for r in docs)
    print(f"wrote scripts/vector_store_dump.txt  (documents={len(docs)}, total_vectors={total_vecs})")


if __name__ == "__main__":
    main()
