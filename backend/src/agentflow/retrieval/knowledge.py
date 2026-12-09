"""Document parsing, chunking, and local full-text retrieval."""

import hashlib
import io
import json
import os
import re
import tempfile
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from pypdf import PdfReader, PdfWriter

from agentflow.persistence import store

ACCESS_LEVELS = ["public", "internal", "confidential", "secret"]


def allowed_levels(clearance):
    """Levels a task with this clearance may read; unknown clearance fails closed."""
    if clearance not in ACCESS_LEVELS:
        clearance = "public"
    return ACCESS_LEVELS[:ACCESS_LEVELS.index(clearance) + 1]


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


def parse(name: str, content: bytes):
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf":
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
        paragraphs = root.iter(ns + "p")
        return [(f"paragraph {i + 1}", "".join(t.text or "" for t in p.iter(ns + "t")))
                for i, p in enumerate(paragraphs)]
    if suffix == ".txt":
        return [("text", content.decode("utf-8-sig"))]
    raise ValueError("Only PDF, DOCX and TXT files are supported")


def add_document(folder_id, name, content, access_level="public"):
    if access_level not in ACCESS_LEVELS:
        access_level = "public"
    parts = parse(name, content)
    body = "\n".join(text for _, text in parts)
    if not body.strip():
        raise ValueError("No extractable text found")
    content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    existing = store.one("SELECT id FROM documents WHERE content_hash=?", (content_hash,))
    if existing:
        return existing["id"]  # content-addressed dedup
    doc_id = store.new_id()
    with store.db() as c:
        c.execute("INSERT INTO documents(id,folder_id,name,body,access_level,content_hash) "
                  "VALUES(?,?,?,?,?,?)",
                  (doc_id, folder_id, name, body, access_level, content_hash))
        for location, text in parts:
            for offset in range(0, len(text), 800):
                chunk = text[offset:offset + 1000].strip()
                if chunk:
                    c.execute("INSERT INTO chunks(id,document_id,location,body) VALUES(?,?,?,?)",
                              (store.new_id(), doc_id, f"{location}, char {offset + 1}", chunk))
    return doc_id


def search(query, limit=5, clearance="public"):
    terms = re.findall(r"[\w\u4e00-\u9fff]+", query.lower())
    if not terms:
        return []
    allowed = allowed_levels(clearance)
    marks = ",".join("?" for _ in allowed)
    expression = " OR ".join(f'"{term}"' for term in terms[:12])
    found = store.rows(f"""SELECT c.id,d.id AS document_id,d.name AS document,
      c.location,c.body,bm25(chunk_search) AS rank
      FROM chunk_search JOIN chunks c ON c.rowid=chunk_search.rowid
      JOIN documents d ON d.id=c.document_id
      WHERE chunk_search MATCH ? AND d.access_level IN ({marks})
      ORDER BY rank LIMIT ?""", (expression, *allowed, limit))
    if found:
        return found
    # SQLite's default tokenizer treats a Chinese sentence as one token. Fall back
    # to overlapping characters so Chinese source text remains searchable locally.
    chinese = re.findall(r"[\u4e00-\u9fff]", query)
    words = [x for x in terms if re.search(r"[a-z0-9]", x)]
    needles = list(dict.fromkeys(words + chinese))[:20]
    if not needles:
        return []
    candidates = store.rows(f"""SELECT c.id,d.id AS document_id,d.name AS document,
        c.location,c.body FROM chunks c JOIN documents d ON d.id=c.document_id
        WHERE d.access_level IN ({marks})""", tuple(allowed))
    scored = []
    for item in candidates:
        lower = item["body"].lower()
        score = sum(lower.count(x) for x in needles)
        if score:
            item["rank"] = -score
            scored.append(item)
    return sorted(scored, key=lambda x: x["rank"])[:limit]
