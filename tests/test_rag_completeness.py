# -*- coding: utf-8 -*-
"""Regression coverage for the RAG / PDF completeness work.

Covers: stable document identity + old->new citation resolution, owner and
structure metadata, explicit PDF typing and layout elements, per-stage
retrieval traces, deterministic conflict detection, sentence-level claim
verification, the five new evidence tools, and the document API.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentflow import engine, tools

from agentflow.persistence import store

from agentflow.retrieval import agentic, citations, conflicts, knowledge, pdf_layout, trace, viking


def _pdf_bytes(lines):
    """Build a small digital PDF with a real text layer (no OCR needed)."""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72
    for line in lines:
        page.insert_text((72, y), line, fontsize=11)
        y += 20
    return doc.write()


class _IsolatedDb:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "agentflow.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.original
        try:
            self.temp.cleanup()
        except (PermissionError, OSError):
            pass  # Windows occasionally holds the sqlite WAL handle


class StabilityTest(_IsolatedDb, unittest.TestCase):
    def test_reupload_keeps_stable_key_and_resolves_old_citation(self):
        old_id = knowledge.add_document(None, "report.txt", b"alpha budget 200.", owner="alice")
        old = store.one("SELECT id,stable_key,owner,version FROM documents WHERE id=?", (old_id,))
        self.assertEqual(old["owner"], "alice")
        self.assertTrue(old["stable_key"])
        self.assertEqual(old["version"], 1)

        new_id = knowledge.add_document(None, "report.txt", b"beta budget 500 revised.", owner="alice")
        self.assertNotEqual(old_id, new_id)
        new = store.one("SELECT stable_key,version,superseded FROM documents WHERE id=?", (new_id,))
        self.assertEqual(old["stable_key"], new["stable_key"])
        self.assertEqual(new["version"], 2)
        self.assertEqual(store.one("SELECT superseded FROM documents WHERE id=?",
                                   (old_id,))["superseded"], 1)
        self.assertEqual(store.resolve_document_id(old_id), new_id)

        old_chunk = store.one("SELECT location FROM chunks WHERE document_id=? LIMIT 1", (old_id,))
        chunk, resolution = store.resolve_chunk(old_id, old_chunk["location"])
        self.assertIsNotNone(chunk)
        self.assertEqual(resolution["document_id"], new_id)
        self.assertEqual(resolution["resolved_by"], "current_version")
        # An alias row must exist so links whose location moved still resolve.
        aliases = store.rows("SELECT * FROM chunk_aliases WHERE old_document_id=?", (old_id,))
        self.assertTrue(aliases)

    def test_new_document_columns_and_chunk_block_typing(self):
        doc_id = knowledge.add_document(None, "notes.txt", b"| a | b |\n| 1 | 2 |\n", owner="bob")
        doc = store.one("SELECT owner,pdf_type,layout_meta,stable_key FROM documents WHERE id=?",
                        (doc_id,))
        self.assertEqual(doc["owner"], "bob")
        self.assertEqual(doc["layout_meta"], "{}")
        self.assertTrue(doc["stable_key"])
        chunk = store.one("SELECT block_type,element_label FROM chunks WHERE document_id=? LIMIT 1",
                          (doc_id,))
        self.assertIn(chunk["block_type"], {"text", "table", "caption", "formula"})
        self.assertEqual(chunk["element_label"], "")
        # The classifier itself must recognise markdown tables and captions.
        self.assertEqual(knowledge._classify_block("| a | b |\n| 1 | 2 |\n")[0], "table")
        self.assertEqual(knowledge._classify_block("Table 1: annual budget")[0], "caption")
        cols = {r["name"] for r in store.rows("PRAGMA table_info(documents)")}
        self.assertTrue({"stable_key", "owner", "pdf_type", "layout_meta"}.issubset(cols))
        chunk_cols = {r["name"] for r in store.rows("PRAGMA table_info(chunks)")}
        self.assertTrue({"block_type", "element_label"}.issubset(chunk_cols))

    def test_legacy_rows_get_stable_key_backfilled(self):
        with store.db() as c:
            c.execute("INSERT INTO documents(id,name,body,access_level,superseded) "
                      "VALUES('legacy','legacy.txt','old text','public',0)")
            c.execute("UPDATE documents SET stable_key=NULL WHERE id='legacy'")
        store.init()
        row = store.one("SELECT stable_key FROM documents WHERE id='legacy'")
        self.assertEqual(row["stable_key"], store.stable_key("legacy.txt", None, "public"))


class LayoutTest(_IsolatedDb, unittest.TestCase):
    def test_pdf_layout_classify_and_extract(self):
        data = _pdf_bytes([
            "Budget total is 200 million yuan for the 2024 annual plan.",
            "Table 1: Annual budget summary by department and fiscal year.",
            "Figure 2: Spending trend across fiscal years 2020 to 2024.",
        ])
        meta = pdf_layout.classify(data)
        self.assertEqual(meta["type"], "text")
        self.assertEqual(meta["pages"], 1)
        elements = pdf_layout.extract_elements(data)
        self.assertTrue(any(e["kind"] == "caption" and "Table 1" in e["label"]
                            for e in elements))
        self.assertTrue(any(e["kind"] == "caption" and "Figure" in e["label"]
                            for e in elements))

    def test_pdf_import_records_type_and_addressable_elements(self):
        data = _pdf_bytes([
            "Budget total is 200 million yuan for the 2024 annual plan.",
            "Table 1: Annual budget summary by department and fiscal year.",
            "Figure 2: Spending trend across fiscal years 2020 to 2024.",
        ])
        # Bypass the optional layout/OCR models: their temp directories and
        # subprocess output are unreliable on Windows and are not what this
        # test is about. Native pypdf text extraction is enough here.
        with patch.object(knowledge, "_fitz_markdown_parts", return_value=None), \
             patch.object(knowledge, "_pdf_markdown_parts", return_value=None):
            doc_id = knowledge.add_document(None, "layout.pdf", data, owner="carol")
        doc = store.one("SELECT owner,pdf_type,layout_meta FROM documents WHERE id=?", (doc_id,))
        self.assertEqual(doc["owner"], "carol")
        self.assertIn(doc["pdf_type"], {"text", "mixed", "layout-heavy"})
        meta = json.loads(doc["layout_meta"])
        self.assertEqual(meta["pages"], 1)
        elements = store.list_document_elements(doc_id)
        self.assertTrue(any(e["kind"] == "caption" for e in elements))


class TraceTest(_IsolatedDb, unittest.TestCase):
    def setUp(self):
        super().setUp()
        knowledge.add_document(None, "budget.txt", b"The annual budget is 200 million yuan.")

    def test_hybrid_search_emits_all_stages(self):
        stages = []
        with trace.scope(lambda stage, payload: stages.append((stage, payload))):
            knowledge.search("budget", clearance="public")
        by_stage = dict(stages)
        for expected in ("retrieval.start", "retrieval.bm25", "retrieval.vector",
                         "retrieval.rrf", "retrieval.rerank", "retrieval.final"):
            self.assertIn(expected, by_stage, f"missing stage {expected}")
        self.assertEqual(by_stage["retrieval.start"]["query"], "budget")
        self.assertIn("top", by_stage["retrieval.bm25"])

    def test_agentic_deep_search_emits_rewrite_and_sufficiency(self):
        def fake_model(prompt, **_kw):
            if "检索改写器" in prompt:
                return json.dumps(["budget", "annual budget figure"])
            return json.dumps({"sufficient": True, "gaps": []})

        stages = []
        with patch.object(agentic, "model_available", return_value=True), \
             patch("agentflow.runtime.gateway.model", side_effect=fake_model), \
             trace.scope(lambda stage, payload: stages.append((stage, payload))):
            agentic.search_deep("budget", clearance="public")
        names = [s for s, _ in stages]
        self.assertIn("query.rewrite", names)
        self.assertIn("retrieval.deep.variant", names)
        self.assertIn("evidence.sufficiency", names)
        self.assertIn("retrieval.deep.result", names)

    def test_viking_search_reports_all_granularities(self):
        stages = []
        with trace.scope(lambda stage, payload: stages.append((stage, payload))):
            viking.search("budget", clearance="public")
        payload = dict(stages)["viking.search"]
        self.assertEqual(set(payload), {"query", "chunks", "abstracts", "pages"})

    def test_engine_turn_persists_retrieval_stage_events(self):
        def fake_model(prompt, **kw):
            if prompt.startswith("Return ONLY a JSON"):
                return json.dumps({"steps": ["检索证据", "撰写结论"]})
            if prompt.startswith("Review "):
                return json.dumps({"approved": True, "reason": "", "revision": "",
                                   "follow_up_query": ""})
            answer = prompt.split("Evidence:\n", 1)[-1].strip()
            if kw.get("on_delta"):
                kw["on_delta"](answer)
            return answer

        with patch.object(engine, "model", side_effect=fake_model), \
             patch.object(engine, "launch", side_effect=engine._work):
            task_id = engine.create("What is the annual budget?")
        kinds = {r["kind"] for r in store.rows(
            "SELECT kind FROM events WHERE task_id=?", (task_id,))}
        self.assertIn("retrieval_stage", kinds)
        self.assertIn("claim_verification", kinds)
        item = store.task(task_id)
        self.assertEqual(item["status"], "completed")

    def test_conflicting_evidence_is_emitted_before_generation(self):
        knowledge.add_document(None, "a.txt",
                               "预算总额为 200 万元，2024 年批准，用于设备采购。".encode())
        knowledge.add_document(None, "b.txt",
                               "预算总额为 500 万元，2024 年批准，用于设备采购。".encode())

        def fake_model(prompt, **kw):
            if prompt.startswith("Return ONLY a JSON"):
                return json.dumps({"steps": ["检索预算证据", "撰写结论"]})
            if prompt.startswith("Review "):
                return json.dumps({"approved": True, "reason": "", "revision": "",
                                   "follow_up_query": ""})
            answer = prompt.split("Evidence:\n", 1)[-1].strip()
            if kw.get("on_delta"):
                kw["on_delta"](answer)
            return answer

        with patch.object(engine, "model", side_effect=fake_model), \
             patch.object(engine, "launch", side_effect=engine._work):
            task_id = engine.create("查询预算总额是多少")
        events = store.rows(
            "SELECT payload FROM events WHERE task_id=? AND kind='evidence_conflicts'", (task_id,))
        self.assertTrue(events, "expected a deterministic conflict event before generation")
        self.assertGreater(json.loads(events[0]["payload"])["count"], 0)


class ConflictTest(unittest.TestCase):
    def test_detects_cross_document_numeric_conflict(self):
        hits = [
            {"document": "a.txt", "document_id": "a", "location": "text, char 1",
             "body": "预算总额为 200 万元，2024 年批准，用于设备采购。"},
            {"document": "b.txt", "document_id": "b", "location": "text, char 1",
             "body": "预算总额为 500 万元，2024 年批准，用于设备采购。"},
        ]
        found = conflicts.detect(hits)
        self.assertTrue(any(f["type"] == "numeric" for f in found))
        serialized = json.dumps(found, ensure_ascii=False)
        self.assertIn("200", serialized)
        self.assertIn("500", serialized)
        self.assertIn("并列呈现", conflicts.format_for_prompt(found))

    def test_numbers_in_one_document_are_not_conflicts(self):
        hits = [{"document": "a.txt", "document_id": "a", "location": "text, char 1",
                 "body": "预算总额为 200 万元，采购预算为 500 万元。"}]
        self.assertEqual(conflicts.detect(hits), [])

    def test_empty_evidence_is_safe(self):
        self.assertEqual(conflicts.detect([]), [])
        self.assertEqual(conflicts.format_for_prompt([]), "")


class CitationTest(unittest.TestCase):
    HITS = [{"document": "a.txt", "location": "text, char 1",
             "body": "预算总额为 200 万元，2024 年批准。"}]

    def test_wrong_number_with_real_citation_is_unsupported(self):
        ok, _, _ = citations.claim_supported("预算总额为 200 万元。", self.HITS[0]["body"])
        self.assertTrue(ok)
        bad, _, _ = citations.claim_supported("预算总额为 500 万元。", self.HITS[0]["body"])
        self.assertFalse(bad)

    def test_verify_reports_decorative_citation(self):
        text = "预算总额为 500 万元，已获批准。[a.txt, text, char 1]"
        report = citations.verify(text, self.HITS)
        self.assertEqual(report["mode"], "rules")
        self.assertEqual(report["checked"], 1)
        self.assertEqual(report["supported"], 0)
        self.assertEqual(len(report["unsupported"]), 1)
        self.assertEqual(report["unsupported"][0]["reference_found"], True)

    def test_split_claims_attaches_trailing_citations(self):
        claims = citations.split_claims("第一句成立。[a.txt, text, char 1] 第二句成立。")
        self.assertEqual(len(claims), 2)
        self.assertEqual(len(claims[0]["refs"]), 1)


class ToolTest(_IsolatedDb, unittest.TestCase):
    def test_five_evidence_tools_registered_and_usable(self):
        store.run("INSERT INTO tasks(id,goal,status,plan) VALUES('t1','goal','queued','[]')")
        doc_id = knowledge.add_document(None, "manual.txt", b"Budget 200 million. Table 1: summary.")
        registry = tools.personal_tools("t1", "public", emit=lambda *a, **k: None,
                                        model=lambda *a, **k: "")
        names = {s["name"] for s in registry.schemas()}
        for expected in ("read_page", "search_pages", "extract_table",
                         "analyze_chart", "quote_source", "search_knowledge"):
            self.assertIn(expected, names)

        chunk = store.one("SELECT location FROM chunks WHERE document_id=? LIMIT 1", (doc_id,))
        quoted = registry.execute("quote_source", json.dumps(
            {"document_id": doc_id, "location": chunk["location"]}))
        self.assertIn("Budget", quoted["quote"])
        self.assertEqual(quoted["resolution"]["resolved_by"], "exact")

        elements = registry.execute("extract_table", json.dumps({"document_id": doc_id}))
        self.assertIn("count", elements)
        self.assertEqual(elements["kind"], "table")

        page = registry.execute("read_page", json.dumps({"document_id": doc_id, "page": 1}))
        self.assertIn("chunks", page)
        self.assertIn("elements", page)
        charts = registry.execute("analyze_chart", json.dumps({"document_id": doc_id}))
        self.assertIn("count", charts)
        pages = registry.execute("search_pages", json.dumps({"query": "budget"}))
        self.assertIsInstance(pages, list)

        clearance_denied = registry.execute("quote_source", json.dumps(
            {"document_id": "missing-doc", "location": "text, char 1"}))
        self.assertIn("error", clearance_denied)

    def test_search_knowledge_exposes_page_hits(self):
        store.run("INSERT INTO tasks(id,goal,status,plan) VALUES('t2','goal','queued','[]')")
        knowledge.add_document(None, "manual.txt", b"Budget 200 million.")
        registry = tools.personal_tools("t2", "public", emit=lambda *a, **k: None,
                                        model=lambda *a, **k: "")
        result = registry.execute("search_knowledge", json.dumps({"query": "budget"}))
        self.assertIn("pages", result)
        self.assertIsInstance(result["pages"], list)


class ApiTest(_IsolatedDb, unittest.TestCase):
    def test_document_api_exposes_metadata_and_resolves_stale_chunk(self):
        from fastapi.testclient import TestClient
        from agentflow.app import app

        old_id = knowledge.add_document(None, "spec.txt", b"alpha budget 200.", owner="dave")
        new_id = knowledge.add_document(None, "spec.txt", b"beta budget 500 revised.", owner="dave")
        with TestClient(app) as client:
            listing = client.get("/api/documents").json()["documents"]
            self.assertEqual({d["owner"] for d in listing}, {"dave"})
            self.assertTrue(all("pdf_type" in d and "stable_key" in d for d in listing))
            chunk = store.one("SELECT location FROM chunks WHERE document_id=? LIMIT 1", (old_id,))
            response = client.get(f"/api/documents/{old_id}/chunk",
                                  params={"location": chunk["location"]})
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["resolution"]["document_id"], new_id)
            self.assertIn("beta", body["body"])

    def test_upload_accepts_owner(self):
        from fastapi.testclient import TestClient
        from agentflow.app import app

        with TestClient(app) as client:
            response = client.post("/api/documents",
                                   files={"file": ("owner.txt", b"owned content", "text/plain")},
                                   data={"owner": "erin", "access_level": "public"})
            self.assertEqual(response.status_code, 200)
        # The import runs in a background thread; wait briefly for it to land.
        import time
        for _ in range(40):
            row = store.one("SELECT owner FROM documents WHERE name='owner.txt'")
            if row:
                self.assertEqual(row["owner"], "erin")
                return
            time.sleep(0.05)
        self.fail("background import did not persist the document")


if __name__ == "__main__":
    unittest.main()
