"""Document parsing, chunking, and local full-text retrieval."""

import io
import re
from xml.etree import ElementTree
from zipfile import ZipFile
from pathlib import Path

from pypdf import PdfReader

from agentflow import store


def parse(name: str, content: bytes):
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf":
        return [(f"page {i + 1}", page.extract_text() or "")
                for i, page in enumerate(PdfReader(io.BytesIO(content)).pages)]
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


def add_document(folder_id, name, content):
    parts = parse(name, content)
    body = "\n".join(text for _, text in parts)
    if not body.strip():
        raise ValueError("No extractable text found")
    doc_id = store.new_id()
    with store.db() as c:
        c.execute("INSERT INTO documents(id,folder_id,name,body) VALUES(?,?,?,?)",
                  (doc_id, folder_id, name, body))
        for location, text in parts:
            for offset in range(0, len(text), 800):
                chunk = text[offset:offset + 1000].strip()
                if chunk:
                    c.execute("INSERT INTO chunks(id,document_id,location,body) VALUES(?,?,?,?)",
                              (store.new_id(), doc_id, f"{location}, char {offset + 1}", chunk))
    return doc_id


def search(query, limit=5):
    terms = re.findall(r"[\w\u4e00-\u9fff]+", query.lower())
    if not terms:
        return []
    expression = " OR ".join(f'"{term}"' for term in terms[:12])
    found = store.rows("""SELECT c.id,d.id AS document_id,d.name AS document,
      c.location,c.body,bm25(chunk_search) AS rank
      FROM chunk_search JOIN chunks c ON c.rowid=chunk_search.rowid
      JOIN documents d ON d.id=c.document_id
      WHERE chunk_search MATCH ? ORDER BY rank LIMIT ?""", (expression, limit))
    if found:
        return found
    # SQLite's default tokenizer treats a Chinese sentence as one token. Fall back
    # to overlapping characters so Chinese source text remains searchable locally.
    chinese = re.findall(r"[\u4e00-\u9fff]", query)
    words = [x for x in terms if re.search(r"[a-z0-9]", x)]
    needles = list(dict.fromkeys(words + chinese))[:20]
    if not needles:
        return []
    candidates = store.rows("""SELECT c.id,d.id AS document_id,d.name AS document,
        c.location,c.body FROM chunks c JOIN documents d ON d.id=c.document_id""")
    scored = []
    for item in candidates:
        lower = item["body"].lower()
        score = sum(lower.count(x) for x in needles)
        if score:
            item["rank"] = -score
            scored.append(item)
    return sorted(scored, key=lambda x: x["rank"])[:limit]
