"""Hybrid retrieval: jieba BM25 + dense vector + RRF fusion + rerank + adjacent expansion.

Pipeline (multi-recall BM25 + vector, RRF fusion, Cross-Encoder rerank):

    query → jieba segment → BM25 (FTS5 over segmented text)
                          ↘
                           RRF fusion → (optional API bge-reranker) → adjacent chunk expansion
                          ↗
    query → API embedding → dense cosine top-k (numpy brute-force)

Every stage degrades gracefully: without an API key the vector and rerank legs
are skipped and retrieval falls back to jieba BM25 only.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import jieba
import numpy as np
from pypdf import PdfReader, PdfWriter

from agentflow.persistence import store
from agentflow.retrieval import chunking, vector


def _ensure_paddle_cache() -> None:
    """Redirect PaddlePaddle's model cache and disable OneDNN on Windows.

    ``~/.paddlex`` (HOME) is blocked by the sandbox, so model downloads and
    their lock files fail with a permission error; point the cache at the repo
    so PaddleOCR/PP-StructureV3 can download and load models. OneDNN/MKLDNN
    crashes on Windows (``pir::ArrayAttribute<DoubleAttribute>``), so disable it.
    """
    if os.name == "nt":
        os.environ.setdefault("FLAGS_use_mkldnn", "0")
        os.environ.setdefault("PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT", "0")
    if "PADDLE_PDX_CACHE_HOME" not in os.environ:
        os.environ["PADDLE_PDX_CACHE_HOME"] = str(Path(__file__).resolve().parents[4] / ".paddlex")


_ensure_paddle_cache()

ACCESS_LEVELS = ["public", "internal", "confidential", "secret"]

_CJK = re.compile(r"[\u4e00-\u9fff]")
_ASCII = re.compile(r"[a-zA-Z0-9]")


def allowed_levels(clearance):
    """Levels a task with this clearance may read; unknown clearance fails closed."""
    if clearance not in ACCESS_LEVELS:
        clearance = "public"
    return ACCESS_LEVELS[: ACCESS_LEVELS.index(clearance) + 1]


def segment(text: str) -> list[str]:
    """jieba search-mode tokenize, keeping CJK words and ASCII/numeric tokens.

    ``lcut_for_search`` splits compound words into searchable sub-words (e.g.
    「预算表」→「预算」「表」), so a query for a sub-word still matches.
    """
    tokens = []
    for tok in jieba.lcut_for_search(text):
        tok = tok.strip()
        if tok and (_CJK.search(tok) or _ASCII.search(tok)):
            tokens.append(tok)
    return tokens


def segment_text(text: str) -> str:
    return " ".join(segment(text))


# ---------------------------------------------------------------- OCR / parse
@lru_cache(maxsize=1)
def _ocr_pipeline():
    if os.name == "nt":
        os.environ.setdefault("FLAGS_use_mkldnn", "0")
        os.environ.setdefault("PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT", "0")
    try:
        from paddleocr import PaddleOCR
    except ImportError as exc:
        raise RuntimeError("扫描版 PDF 需要 PaddleOCR：运行 uv sync --extra ocr") from exc
    return PaddleOCR(
        text_detection_model_name="PP-OCRv5_mobile_det",
        text_recognition_model_name="PP-OCRv5_mobile_rec",
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
    )


def _ocr_page(page):
    """Recognize one PDF page while retaining its original page number."""
    with tempfile.TemporaryDirectory() as directory:
        pdf_path = Path(directory) / "page.pdf"
        result_path = Path(directory) / "result.json"
        writer = PdfWriter()
        writer.add_page(page)
        with pdf_path.open("wb") as stream:
            writer.write(stream)
        lines = []
        for result in _ocr_pipeline().predict(str(pdf_path)):
            result.save_to_json(str(result_path))
            payload = json.loads(result_path.read_text(encoding="utf-8"))
            lines.extend(payload.get("res", payload).get("rec_texts", []))
        return "\n".join(line for line in lines if line.strip())


def _docx_heading_level(style: str) -> int | None:
    """Map a Word paragraph style id (Heading1, 标题 1, 1) to a 1-6 level."""
    style = (style or "").strip()
    match = re.match(r"(?:heading|标题)\s*(\d+)", style, re.IGNORECASE)
    if match:
        return int(match.group(1))
    match = re.match(r"^(\d+)$", style)
    if match:
        return int(match.group(1))
    return None


# ---------------------------------------------------------------- layout structure
# PP-StructureV3 is a heavy, optional layout model: it turns a PDF into markdown
# (headings, tables, formulas). It needs `paddlex[ocr]` and several downloaded
# models; when unavailable we fall back to native text extraction + OCR.
_structure_unavailable = False


@lru_cache(maxsize=1)
def _structure_pipeline():
    from paddleocr import PPStructureV3
    return PPStructureV3(
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        use_seal_recognition=False,
        use_formula_recognition=False,
        use_chart_recognition=False,
        use_table_recognition=True,
        format_block_content=True,
    )


def _extract_markdown(result) -> str:
    """Pull the markdown string from a PP-StructureV3 result (defensive shapes)."""
    # result.markdown is a property returning {"markdown_texts": str, "markdown_images": {...}}
    try:
        md = result.markdown
    except Exception:
        md = None
    if isinstance(md, dict):
        for key in ("markdown_texts", "markdown"):
            text = md.get(key)
            if isinstance(text, str) and text.strip():
                return text.strip()
    for candidate in (result, getattr(result, "json", None), getattr(result, "res", None)):
        if not isinstance(candidate, dict):
            continue
        md = candidate.get("markdown")
        if isinstance(md, str) and md.strip():
            return md.strip()
        res = candidate.get("res")
        if isinstance(res, dict) and isinstance(res.get("markdown"), str):
            return res["markdown"].strip()
    return ""


def _pdf_markdown_parts(content: bytes) -> list[tuple[str, str]] | None:
    """Convert PDF bytes to per-page markdown via the layout model; None if unavailable."""
    global _structure_unavailable
    if _structure_unavailable:
        return None
    try:
        pipeline = _structure_pipeline()
    except Exception:
        _structure_unavailable = True
        return None
    with tempfile.TemporaryDirectory() as directory:
        pdf_path = Path(directory) / "doc.pdf"
        pdf_path.write_bytes(content)
        try:
            results = pipeline.predict(str(pdf_path))
        except Exception:
            _structure_unavailable = True
            return None
    parts = []
    for i, result in enumerate(results):
        md = _extract_markdown(result)
        if md.strip():
            parts.append((f"page {i + 1}", md))
    return parts or None


def _fitz_markdown_parts(content: bytes) -> list[tuple[str, str]] | None:
    """Fast structure extraction for digital (text-layer) PDFs via PyMuPDF.

    Uses font-size heuristics to emit ``#`` headings and ``|`` tables in
    milliseconds per page, and returns **per-page** parts (``page N``) so the
    original page can always be located. Returns ``None`` for scanned PDFs
    (no text layer) or when PyMuPDF is unavailable.
    """
    try:
        import pymupdf4llm
    except ImportError:
        return None
    with tempfile.TemporaryDirectory() as directory:
        pdf_path = Path(directory) / "doc.pdf"
        pdf_path.write_bytes(content)
        try:
            chunks = pymupdf4llm.to_markdown(str(pdf_path), write_images=False, page_chunks=True)
        except Exception:
            return None
    if isinstance(chunks, str):
        # page_chunks not honored (older pymupdf4llm): single markdown part.
        return [("markdown", chunks.strip())] if chunks.strip() else None
    parts: list[tuple[str, str]] = []
    for i, chunk in enumerate(chunks or []):
        if isinstance(chunk, dict):
            text = chunk.get("text") or ""
            meta = chunk.get("metadata") or {}
            page = meta.get("page") or (i + 1)
        else:
            text = str(chunk)
            page = i + 1
        if text.strip():
            parts.append((f"page {page}", text.strip()))
    return parts or None


def parse(name: str, content: bytes):
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf":
        # Tiered structure extraction, fastest first:
        #   1. PyMuPDF font-size heuristic (digital PDFs, ms/page)
        #   2. PP-StructureV3 layout model (scanned/complex, s/page)
        #   3. native text + PaddleOCR (last resort)
        parts = _fitz_markdown_parts(content)
        if parts:
            return parts
        parts = _pdf_markdown_parts(content)
        if parts:
            return parts
        parts = []
        for i, page in enumerate(PdfReader(io.BytesIO(content)).pages):
            text = page.extract_text() or ""
            if len(text.strip()) < 30:
                try:
                    recognized = _ocr_page(page)
                except RuntimeError:
                    if not text.strip():
                        raise
                else:
                    if recognized.strip():
                        parts.append((f"page {i + 1} (OCR)", recognized))
                        continue
            parts.append((f"page {i + 1}", text))
        return parts
    if suffix == ".docx":
        with ZipFile(io.BytesIO(content)) as archive:
            root = ElementTree.fromstring(archive.read("word/document.xml"))
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        parts = []
        for i, p in enumerate(root.iter(ns + "p")):
            style = ""
            ppr = p.find(ns + "pPr")
            if ppr is not None:
                pstyle = ppr.find(ns + "pStyle")
                if pstyle is not None:
                    style = pstyle.get(ns + "val", "") or ""
            text = "".join(t.text or "" for t in p.iter(ns + "t"))
            level = _docx_heading_level(style)
            if level:
                text = "#" * level + " " + text
            parts.append((f"paragraph {i + 1}", text))
        return parts
    if suffix == ".txt":
        return [("text", content.decode("utf-8-sig"))]
    raise ValueError("Only PDF, DOCX and TXT files are supported")


# ---------------------------------------------------------------- embedding
def embeddings_available() -> bool:
    return bool(os.getenv("AGENTFLOW_MODEL_API_KEY"))


def _embed(texts: list[str]) -> list[list[float]]:
    from agentflow.runtime import gateway
    return gateway.embed(texts)


def _rerank(query: str, documents: list[str], top_n: int | None = None):
    from agentflow.runtime import gateway
    return gateway.rerank(query, documents, top_n=top_n)


# ---------------------------------------------------------------- indexing
def add_document(folder_id, name, content, access_level="public", on_progress=None):
    if access_level not in ACCESS_LEVELS:
        access_level = "public"
    if on_progress:
        on_progress("解析文档结构")
    parts = parse(name, content)
    body = "\n".join(text for _, text in parts)
    if not body.strip():
        raise ValueError("No extractable text found")
    content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    # Versioning: a re-upload under the same identity (name + folder + access_level)
    # supersedes the previous version. Identical content is a no-op (dedup); a
    # different body retires the old row so retrieval never mixes stale facts
    # with fresh ones (the "200 -> 500" conflict scenario).
    existing = store.one(
        "SELECT id, version, content_hash FROM documents WHERE name=? "
        "AND access_level=? AND folder_id IS ? AND superseded=0 "
        "ORDER BY version DESC LIMIT 1",
        (name, access_level, folder_id))
    if existing:
        if existing["content_hash"] == content_hash:
            return existing["id"]
        doc_id = store.new_id()
        version = (existing["version"] or 1) + 1
        with store.db() as c:
            c.execute("UPDATE documents SET superseded=1, updated_at=? WHERE id=?",
                      (now, existing["id"]))
    else:
        doc_id = store.new_id()
        version = 1
    # Save the original file verbatim so the reader can show the PDF/MD/TXT.
    ext = Path(name).suffix.lower() or ".txt"
    originals_dir = store.DB_PATH.parent / "originals"
    originals_dir.mkdir(parents=True, exist_ok=True)
    (originals_dir / f"{doc_id}{ext}").write_bytes(content)
    if on_progress:
        on_progress("切块与分词")
    heading_stack: list[tuple[int, str]] = []
    semantic = embeddings_available()
    chunk_objs = []
    for location, text in parts:
        chunks = (chunking.chunk_text_semantic(text, embed=_embed, location=location,
                                               heading_stack=heading_stack)
                  if semantic else
                  chunking.chunk_text(text, location=location, heading_stack=heading_stack))
        chunk_objs.extend(chunks)
    # Build the VikingRAG section tree (directory) from heading paths; each chunk
    # maps to its finest section. Sections are URI-addressable by id; the tree is
    # materialized via parent_id for scoped access.
    section_ids: dict[tuple[str, ...], str] = {}
    sections: list[tuple] = []
    chunk_rows = []
    for ch in chunk_objs:
        section_id = None
        path = ch.heading_path
        if path:
            parent_id = None
            for i in range(len(path)):
                prefix = path[:i + 1]
                if prefix not in section_ids:
                    sid = store.new_id()
                    section_ids[prefix] = sid
                    sections.append((sid, doc_id, parent_id, i + 1, prefix[-1],
                                     json.dumps(list(prefix), ensure_ascii=False)))
                parent_id = section_ids[prefix]
            section_id = section_ids[path]
        chunk_rows.append((store.new_id(), doc_id,
                           f"{ch.location}, char {ch.start + 1}", ch.text,
                           ch.heading, ch.start, ch.end, segment_text(ch.text),
                           ch.heading_level, json.dumps(ch.heading_path, ensure_ascii=False),
                           section_id))
    with store.db() as c:
        c.execute("INSERT INTO documents(id,folder_id,name,body,access_level,content_hash,original_ext,"
                  "version,updated_at,superseded) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (doc_id, folder_id, name, body, access_level, content_hash, ext,
                   version, now, 0))
        for row in sections:
            c.execute("INSERT INTO sections(id,document_id,parent_id,level,title,path) "
                      "VALUES(?,?,?,?,?,?)", row)
        for row in chunk_rows:
            c.execute("INSERT INTO chunks(id,document_id,location,body,heading,start,end,body_seg,"
                      "heading_level,heading_path,section_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)", row)
    # Batch embedding (one API call), best-effort.
    if embeddings_available() and chunk_rows:
        if on_progress:
            on_progress("生成向量")
        try:
            vecs = _embed([r[3] for r in chunk_rows])
            with store.db() as c:
                for (chunk_id, *_rest), vec in zip(chunk_rows, vecs):
                    if vec:
                        c.execute("INSERT INTO chunk_embeddings(chunk_id,dim,vector) VALUES(?,?,?)",
                                  (chunk_id, len(vec), vector.pack(vec)))
        except Exception:
            pass  # degrade to BM25-only indexing
    # Page-level embedding: one vector per document part (a PDF page / docx paragraph
    # block) for coarse semantic location before fine-grained chunk lookup.
    if embeddings_available() and len(parts) > 1:
        try:
            page_texts = [text for _, text in parts if text.strip()]
            page_locations = [location for location, text in parts if text.strip()]
            if page_texts:
                page_vecs = _embed(page_texts)
                with store.db() as c:
                    for (loc, _text), vec in zip(zip(page_locations, page_texts), page_vecs):
                        if vec:
                            c.execute("INSERT INTO page_embeddings(document_id,page_location,dim,vector) "
                                      "VALUES(?,?,?,?)", (doc_id, loc, len(vec), vector.pack(vec)))
        except Exception:
            pass  # page vectors are optional
    # VikingRAG bottom-up abstracts + section embeddings (best-effort, needs model).
    if sections and embeddings_available():
        if on_progress:
            on_progress("生成章节摘要")
        try:
            _build_abstracts(doc_id, on_progress)
            _embed_sections(doc_id)
        except Exception:
            pass  # abstracts are optional navigation aids
    return doc_id


def _summarize(text: str) -> str:
    from agentflow.runtime import gateway
    return gateway.model("用一到两句中文总结下面内容，只输出总结本身：\n" + text,
                         timeout_seconds=30).strip()


def _build_abstracts(doc_id: str, on_progress=None) -> None:
    """Bottom-up abstracts: a leaf summarizes its chunks; an internal node its children."""
    sections = store.sections_of(doc_id)
    if not sections:
        return
    for level in sorted({s["level"] for s in sections}, reverse=True):
        for s in sections:
            if s["level"] != level:
                continue
            children = [c for c in sections if c["parent_id"] == s["id"]]
            if children:
                text = "\n".join(f"- {c['title']}: {c['abstract'] or ''}" for c in children)
            else:
                rows = store.rows("SELECT body FROM chunks WHERE section_id=? LIMIT 20", (s["id"],))
                text = "\n".join(r["body"][:400] for r in rows)
            if not text.strip():
                continue
            abstract = _summarize(text[:4000])
            store.run("UPDATE sections SET abstract=? WHERE id=?", (abstract, s["id"]))


def _embed_sections(doc_id: str) -> None:
    abstracts = [(s["id"], s["abstract"]) for s in store.sections_of(doc_id) if s.get("abstract")]
    if not abstracts:
        return
    vecs = _embed([a for _, a in abstracts])
    with store.db() as c:
        for (sid, _), vec in zip(abstracts, vecs):
            if vec:
                c.execute("INSERT INTO section_embeddings(section_id,dim,vector) VALUES(?,?,?)",
                          (sid, len(vec), vector.pack(vec)))


# ---------------------------------------------------------------- retrieval
def _bm25(query: str, allowed: list[str], marks: str, limit: int) -> list[dict]:
    terms = segment(query)[:12]
    if not terms:
        return []
    expression = " OR ".join(f'"{term}"' for term in terms)
    return [dict(r) for r in store.rows(
        f"""SELECT c.id,d.id AS document_id,d.name AS document,c.location,c.body,
                   c.heading,c.start,c.end,c.heading_level,c.heading_path,
                   bm25(chunk_search_zh) AS rank
            FROM chunk_search_zh JOIN chunks c ON c.rowid=chunk_search_zh.rowid
            JOIN documents d ON d.id=c.document_id
            WHERE chunk_search_zh MATCH ? AND d.access_level IN ({marks}) AND d.superseded=0
            ORDER BY rank LIMIT ?""", (expression, *allowed, limit))]


def _vector(query: str, allowed: list[str], marks: str, limit: int) -> list[dict]:
    rows = store.rows(
        f"""SELECT e.chunk_id,e.dim,e.vector,d.id AS document_id,d.name AS document,
                   c.location,c.body,c.heading,c.start,c.end,c.heading_level,c.heading_path
            FROM chunk_embeddings e JOIN chunks c ON c.id=e.chunk_id
            JOIN documents d ON d.id=c.document_id
            WHERE d.access_level IN ({marks}) AND d.superseded=0""", tuple(allowed))
    if not rows:
        return []
    # Handle a single (dominant) dim; a model switch can leave mixed dims.
    dim = max({r["dim"] for r in rows}, key=lambda d: sum(1 for r in rows if r["dim"] == d))
    same = [r for r in rows if r["dim"] == dim]
    matrix = np.vstack([vector.unpack(r["vector"]) for r in same])
    try:
        qvec = _embed([query])[0]
    except Exception:
        return []
    top = vector.cosine_topk(qvec, matrix, [r["chunk_id"] for r in same], limit)
    by_id = {r["chunk_id"]: r for r in same}
    hits = []
    for chunk_id, score in top:
        r = by_id[chunk_id]
        hits.append({"id": chunk_id, "document_id": r["document_id"], "document": r["document"],
                     "location": r["location"], "body": r["body"], "heading": r["heading"],
                     "start": r["start"], "end": r["end"], "rank": score,
                     "heading_level": r["heading_level"], "heading_path": r["heading_path"]})
    return hits


def _rrf(bm25_hits: list[dict], vector_hits: list[dict], k: int = 60) -> list[dict]:
    scores: dict[str, float] = {}
    for rank, hit in enumerate(bm25_hits):
        scores[hit["id"]] = scores.get(hit["id"], 0.0) + 1.0 / (k + rank + 1)
    for rank, hit in enumerate(vector_hits):
        scores[hit["id"]] = scores.get(hit["id"], 0.0) + 1.0 / (k + rank + 1)
    meta = {h["id"]: h for h in bm25_hits + vector_hits}
    ordered = sorted(scores, key=lambda cid: -scores[cid])
    return [{**meta[cid], "rank": scores[cid]} for cid in ordered]


def _adjacent(hits: list[dict], limit: int) -> list[dict]:
    """Expand each hit with its same-section siblings (parent-section context)."""
    out: list[dict] = []
    seen: set[str] = set()
    for hit in hits:
        for cand in [hit, *_neighbors(hit["document_id"], hit["id"], hit["start"], hit.get("heading") or "")]:
            if cand["id"] not in seen:
                seen.add(cand["id"])
                out.append(cand)
        if len(out) >= limit:
            break
    return out[:limit]


def _neighbors(document_id: str, chunk_id: str, start: int, heading: str) -> list[dict]:
    """Return chunks sharing the innermost heading; fall back to char-distance when untitled."""
    if heading:
        rows = store.rows(
            """SELECT c.id,d.id AS document_id,d.name AS document,c.location,c.body,
                      c.heading,c.start,c.end,c.heading_level,c.heading_path,
                      0.0 AS rank
               FROM chunks c JOIN documents d ON d.id=c.document_id
               WHERE c.document_id=? AND c.id != ? AND c.heading=?
               ORDER BY abs(c.start - ?) LIMIT 3""", (document_id, chunk_id, heading, start))
    else:
        rows = store.rows(
            """SELECT c.id,d.id AS document_id,d.name AS document,c.location,c.body,
                      c.heading,c.start,c.end,c.heading_level,c.heading_path,
                      0.0 AS rank
               FROM chunks c JOIN documents d ON d.id=c.document_id
               WHERE c.document_id=? AND c.id != ?
               ORDER BY abs(c.start - ?) LIMIT 2""", (document_id, chunk_id, start))
    return [dict(r) for r in rows]


def search(query, limit=5, clearance="public"):
    allowed = allowed_levels(clearance)
    marks = ",".join("?" for _ in allowed)
    recall = max(limit * 4, 20)
    bm25_hits = _bm25(query, allowed, marks, recall)
    vector_hits = _vector(query, allowed, marks, recall) if embeddings_available() else []
    fused = _rrf(bm25_hits, vector_hits)
    # Rerank the fused shortlist with the API cross-encoder (best-effort).
    if fused and embeddings_available():
        try:
            docs = [h["body"] for h in fused]
            results = _rerank(query, docs, top_n=max(limit * 2, 10))
            rerank_scores = {r.get("index"): r.get("relevance_score", 0.0)
                             for r in results if r.get("index") is not None}
            if rerank_scores:
                for i, h in enumerate(fused):
                    if i in rerank_scores:
                        h["rank"] = rerank_scores[i]
                fused = sorted(fused, key=lambda h: -h["rank"])
        except Exception:
            pass
    return _adjacent(fused, limit)


def search_pages(query: str, clearance: str = "public", limit: int = 5) -> list[dict]:
    """Coarse page-level semantic search (long PDFs: find the page, then the chunk)."""
    allowed = allowed_levels(clearance)
    marks = ",".join("?" for _ in allowed)
    rows = store.rows(
        f"""SELECT e.document_id,e.page_location,e.dim,e.vector,d.name AS document
             FROM page_embeddings e JOIN documents d ON d.id=e.document_id
             WHERE d.access_level IN ({marks}) AND d.superseded=0""", tuple(allowed))
    if not rows:
        return []
    dim = max({r["dim"] for r in rows}, key=lambda d: sum(1 for r in rows if r["dim"] == d))
    same = [r for r in rows if r["dim"] == dim]
    matrix = np.vstack([vector.unpack(r["vector"]) for r in same])
    try:
        qvec = _embed([query])[0]
    except Exception:
        return []
    top = vector.cosine_topk(qvec, matrix, list(range(len(same))), limit)
    out = []
    for index, score in top:
        r = same[index]
        out.append({"document_id": r["document_id"], "document": r["document"],
                    "page_location": r["page_location"], "rank": score, "type": "page"})
    return out
