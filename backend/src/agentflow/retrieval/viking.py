"""VikingRAG: directory-aware semantic access over structured documents.

Implements the four document-access tools from the VikingRAG paper:
  - Search: semantic retrieval over chunks AND section abstracts (returns URIs).
  - List:   enumerate a directory's children (or the document root).
  - Grep:   lexical (BM25) search scoped to a directory subtree.
  - Read:   load the content of a URI-addressed object (section or chunk).

Every semantic hit carries a URI (section id or chunk id), so an agent can jump
from a semantic match into its enclosing directory and navigate from there —
structures stay external to the prompt and are exposed on demand. Each stage
reports a structured trace record when a task sink is installed.
"""

from __future__ import annotations

import numpy as np

from agentflow.persistence import store
from agentflow.retrieval import knowledge, trace, vector


def search(query: str, clearance: str = "public", limit: int = 5) -> dict:
    """Semantic search over chunks, section abstracts and pages (multi-granular)."""
    chunks = knowledge.search(query, limit=limit, clearance=clearance)
    abstracts = _search_abstracts(query, clearance, limit)
    pages = knowledge.search_pages(query, clearance, limit)
    trace.emit("viking.search", query=query, chunks=len(chunks),
               abstracts=len(abstracts), pages=len(pages))
    return {"chunks": chunks, "abstracts": abstracts, "pages": pages}


def _search_abstracts(query: str, clearance: str, limit: int) -> list[dict]:
    allowed = knowledge.allowed_levels(clearance)
    marks = ",".join("?" for _ in allowed)
    rows = store.rows(
        f"""SELECT e.section_id,e.dim,e.vector,s.document_id,s.title,s.path,s.abstract,s.level,
                   d.name AS document
            FROM section_embeddings e JOIN sections s ON s.id=e.section_id
            JOIN documents d ON d.id=s.document_id
            WHERE d.access_level IN ({marks}) AND d.superseded=0""", tuple(allowed))
    if not rows:
        return []
    dim = max({r["dim"] for r in rows}, key=lambda d: sum(1 for r in rows if r["dim"] == d))
    same = [r for r in rows if r["dim"] == dim]
    matrix = np.vstack([vector.unpack(r["vector"]) for r in same])
    try:
        qvec = knowledge._embed([query])[0]
    except Exception:
        return []
    top = vector.cosine_topk(qvec, matrix, [r["section_id"] for r in same], limit)
    by_id = {r["section_id"]: r for r in same}
    out = []
    for section_id, score in top:
        r = by_id[section_id]
        out.append({"uri": section_id, "type": "section", "level": r["level"],
                    "title": r["title"], "document": r["document"], "document_id": r["document_id"],
                    "abstract": r["abstract"], "path": r["path"], "rank": float(score)})
    return out


def list_children(uri: str | None, document_id: str | None) -> list[dict]:
    """Enumerate a directory's children; ``uri=None`` lists the document root."""
    if uri is None:
        rows = store.rows(
            "SELECT * FROM sections WHERE document_id=? AND parent_id IS NULL ORDER BY level,title",
            (document_id,))
    else:
        rows = store.rows("SELECT * FROM sections WHERE parent_id=? ORDER BY level,title", (uri,))
    out = []
    for r in rows:
        n = store.one("SELECT COUNT(*) AS n FROM chunks WHERE section_id=?", (r["id"],))["n"]
        out.append({"uri": r["id"], "title": r["title"], "level": r["level"],
                    "abstract": r["abstract"], "path": r["path"], "chunk_count": n})
    trace.emit("viking.list", uri=uri or "", document_id=document_id or "", count=len(out))
    return out


def grep(uri: str, query: str, clearance: str = "public", limit: int = 10) -> list[dict]:
    """Lexical (BM25) search over chunks within a directory subtree."""
    allowed = knowledge.allowed_levels(clearance)
    marks = ",".join("?" for _ in allowed)
    terms = knowledge.segment(query)[:12]
    if not terms:
        return []
    expression = " OR ".join(f'"{t}"' for t in terms)
    desc = store.section_descendants(uri)
    ids = ",".join("?" for _ in desc)
    rows = store.rows(
        f"""SELECT c.id,d.id AS document_id,d.name AS document,c.location,c.body,
                   c.heading,c.heading_level,c.heading_path,c.section_id,
                   bm25(chunk_search_zh) AS rank
            FROM chunk_search_zh JOIN chunks c ON c.rowid=chunk_search_zh.rowid
            JOIN documents d ON d.id=c.document_id
            WHERE chunk_search_zh MATCH ? AND c.section_id IN ({ids}) AND d.access_level IN ({marks}) AND d.superseded=0
            ORDER BY rank LIMIT ?""",
        (expression, *[d["id"] for d in desc], *allowed, limit))
    result = [dict(r) for r in rows]
    trace.emit("viking.grep", uri=uri, query=query, hits=len(result))
    return result


def read(uri: str, limit: int = 50) -> dict | None:
    """Load the content of a URI-addressed object (a section or a chunk)."""
    section = store.one("SELECT * FROM sections WHERE id=?", (uri,))
    if section:
        chunks = store.rows("SELECT id,body,heading,location FROM chunks WHERE section_id=? ORDER BY start LIMIT ?",
                            (uri, limit))
        obj = {"type": "section", "uri": uri, "title": section["title"], "level": section["level"],
               "path": section["path"], "abstract": section["abstract"], "chunks": [dict(c) for c in chunks]}
        trace.emit("viking.read", uri=uri, type="section", chunks=len(chunks))
        return obj
    chunk = store.one("SELECT * FROM chunks WHERE id=?", (uri,))
    if chunk:
        obj = {"type": "chunk", "uri": uri, "body": chunk["body"], "heading": chunk["heading"],
               "heading_path": chunk["heading_path"], "document_id": chunk["document_id"],
               "section_id": chunk["section_id"]}
        trace.emit("viking.read", uri=uri, type="chunk", chunks=1)
        return obj
    return None


# ---------------------------------------------------------------- agentic retrieval
def _section_uris(evidence: list[dict]) -> list[str]:
    uris: list[str] = []
    for e in evidence:
        cid = e.get("id")
        if cid:
            row = store.one("SELECT section_id FROM chunks WHERE id=?", (cid,))
            if row and row["section_id"]:
                uris.append(row["section_id"])
    return list(dict.fromkeys(uris))[:5]


def retrieve(query: str, clearance: str = "public", limit: int = 5, max_rounds: int = 2) -> list[dict]:
    """Evidence-gap-driven multi-round retrieval (VikingRAG base).

    Round 1 does multi-granular semantic search (chunks + abstracts); if the model
    judges the evidence insufficient, follow-up rounds Grep the gaps within the
    sections already found, plus a fresh semantic search for each gap.
    """
    from agentflow.retrieval import agentic
    if not agentic.model_available():
        return knowledge.search(query, limit, clearance)

    evidence: dict[str, dict] = {}

    def add(uri, body, heading, rank, document_id, document, section_id=None):
        if uri and uri not in evidence:
            evidence[uri] = {"id": uri, "uri": uri, "body": body, "heading": heading,
                             "rank": rank, "document_id": document_id, "document": document,
                             "section_id": section_id}

    for variant in agentic.rewrite_query(query) or [query]:
        res = search(variant, clearance, limit)
        for h in res["chunks"]:
            add(h["id"], h["body"], h["heading"], h.get("rank", 0.0),
                h["document_id"], h["document"], h.get("section_id"))
        for a in res["abstracts"]:
            add(a["uri"], a["abstract"] or "", a["title"], a["rank"],
                a["document_id"], a["document"])

    for round_index in range(max_rounds):
        verdict = agentic.assess_sufficiency(query, list(evidence.values()))
        trace.emit("viking.round", round=round_index, sufficient=verdict["sufficient"],
                   gaps=verdict["gaps"], evidence=len(evidence))
        if verdict["sufficient"] or not verdict["gaps"]:
            break
        sections = _section_uris(list(evidence.values()))
        for gap in verdict["gaps"][:2]:
            for sec in sections:
                for h in grep(sec, gap, clearance, limit):
                    add(h["id"], h["body"], h["heading"], h["rank"],
                        h["document_id"], h["document"], h["section_id"])
            for h in knowledge.search(gap, limit, clearance):
                add(h["id"], h["body"], h["heading"], h.get("rank", 0.0),
                    h["document_id"], h["document"], h.get("section_id"))
    return sorted(evidence.values(), key=lambda h: -(h.get("rank") or 0.0))[:limit]


# ---------------------------------------------------------------- experience + escalation
def record_experience(query: str, evidence: list[dict], document_id: str | None = None) -> None:
    """Materialize a successful retrieval trace as experience edges (VikingRAG-E)."""
    if not evidence:
        return
    try:
        qvec = knowledge._embed([query])[0]
    except Exception:
        return
    with store.db() as c:
        for e in evidence:
            uri = e.get("uri") or e.get("id")
            if not uri:
                continue
            c.execute("INSERT INTO experience_edges(id,query_embedding,dim,from_uri,to_uri,document_id) "
                      "VALUES(?,?,?,?,?,?)",
                      (store.new_id(), vector.pack(qvec), len(qvec), "", uri, document_id))


def activate_experience(query: str, threshold: float = 0.8, limit: int = 5) -> list[str]:
    """Return answer-supporting URIs from semantically similar past queries."""
    try:
        qvec = knowledge._embed([query])[0]
    except Exception:
        return []
    dim = int(np.asarray(qvec).shape[0])
    rows = store.rows("SELECT to_uri,query_embedding FROM experience_edges WHERE dim=?", (dim,))
    uris: list[str] = []
    for r in rows:
        v = vector.unpack(r["query_embedding"]).astype(np.float32)
        top = vector.cosine_topk(qvec, v.reshape(1, -1), [r["to_uri"]], 1)
        if top and top[0][1] >= threshold:
            uris.append(top[0][0])
    return list(dict.fromkeys(uris))[:limit]


def retrieve_adaptive(query: str, clearance: str = "public", limit: int = 5, max_rounds: int = 2) -> list[dict]:
    """Adaptive escalation (VikingRAG-E+): one-round + experience, escalate only if needed."""
    from agentflow.retrieval import agentic
    if not agentic.model_available():
        return knowledge.search(query, limit, clearance)

    evidence: dict[str, dict] = {}
    for variant in agentic.rewrite_query(query) or [query]:
        res = search(variant, clearance, limit)
        for h in res["chunks"]:
            evidence[h["id"]] = h
        for a in res["abstracts"]:
            evidence[a["uri"]] = {"id": a["uri"], "uri": a["uri"], "body": a["abstract"] or "",
                                  "heading": a["title"], "rank": a["rank"],
                                  "document_id": a["document_id"], "document": a["document"]}
    for uri in activate_experience(query):
        obj = read(uri)
        if obj:
            evidence[uri] = {"id": uri, "uri": uri, "body": (obj.get("body") or obj.get("abstract") or "")[:1000],
                             "heading": obj.get("heading") or obj.get("title"), "rank": 1.0,
                             "document_id": obj.get("document_id") or ""}
    verdict = agentic.assess_sufficiency(query, list(evidence.values()))
    trace.emit("viking.adaptive", sufficient=verdict["sufficient"],
               gaps=verdict["gaps"], evidence=len(evidence), escalated=not verdict["sufficient"])
    if verdict["sufficient"]:
        return sorted(evidence.values(), key=lambda h: -(h.get("rank") or 0.0))[:limit]
    full = retrieve(query, clearance, limit, max_rounds)
    if full:
        record_experience(query, full)
    return full
