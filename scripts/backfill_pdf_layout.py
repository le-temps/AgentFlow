"""Backfill parsed Markdown with figures/tables/formulas for existing PDFs.

Re-parses layout elements from the stored original file and rewrites only
``documents.body`` + ``document_elements`` (and the matching content_hash),
leaving doc ids, versions, chunks and citations untouched. Safe to re-run.

Usage:
    python scripts/backfill_pdf_layout.py            # all PDFs
    python scripts/backfill_pdf_layout.py <doc_id>   # one document
"""

from __future__ import annotations

import hashlib
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "backend" / "src"
sys.path.insert(0, str(SRC))

# Work around the sandbox shim that blocks TemporaryDirectory cleanup on Windows.
_orig_td = tempfile.TemporaryDirectory


def _td(*args, **kwargs):
    kwargs.setdefault("ignore_cleanup_errors", True)
    return _orig_td(*args, **kwargs)


tempfile.TemporaryDirectory = _td

from agentflow.persistence import store  # noqa: E402
from agentflow.retrieval import knowledge, pdf_layout  # noqa: E402


def backfill(doc_id: str) -> str:
    row = store.one("SELECT id,name,original_ext,body,content_hash FROM documents WHERE id=?", (doc_id,))
    if not row or (row["original_ext"] or "").lower() != ".pdf":
        return "skip (not a PDF)"
    original = store.DB_PATH.parent / "originals" / f"{doc_id}.pdf"
    if not original.is_file():
        return "skip (original missing)"
    content = original.read_bytes()
    parts = knowledge.parse(row["name"], content)
    try:
        _meta, elements = pdf_layout.analyze(content)
    except Exception as exc:
        return f"skip (layout failed: {exc})"
    parts = knowledge.enrich_parts_with_elements(content, parts, elements)
    body = "\n".join(text for _, text in parts)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    with store.db() as c:
        c.execute("UPDATE documents SET body=?,content_hash=? WHERE id=?", (body, digest, doc_id))
    if elements:
        store.write_document_elements(doc_id, elements)
    refs = body.count("/api/images/")
    return f"ok body={len(body)} images={refs} elements={len(elements)}"


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        targets = args
    else:
        targets = [r["id"] for r in store.rows(
            "SELECT id FROM documents WHERE lower(original_ext)='.pdf' AND superseded=0")]
    print(f"backfilling {len(targets)} PDF(s)")
    for doc_id in targets:
        try:
            print(f"  {doc_id[:12]} {backfill(doc_id)}", flush=True)
        except Exception as exc:
            print(f"  {doc_id[:12]} ERROR {type(exc).__name__}: {exc}", flush=True)
    print("done")


if __name__ == "__main__":
    main()
