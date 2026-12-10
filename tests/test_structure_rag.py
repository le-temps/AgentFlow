# -*- coding: utf-8 -*-
"""Structure-aware RAG tests: markdown heading levels, paths, DOCX styles, storage."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from agentflow.persistence import store
from agentflow.retrieval import chunking, knowledge


class TestHeadingLevel(unittest.TestCase):
    def test_markdown_atx_levels(self):
        self.assertEqual(chunking.heading_level("# Title"), 1)
        self.assertEqual(chunking.heading_level("### Sub"), 3)
        self.assertEqual(chunking.heading_level("###### Deep"), 6)
        self.assertIsNone(chunking.heading_level("ordinary sentence here"))

    def test_numbered_levels(self):
        self.assertEqual(chunking.heading_level("1. 绪论"), 1)
        self.assertEqual(chunking.heading_level("1.1 方法"), 2)
        self.assertEqual(chunking.heading_level("1.1.1 数据"), 3)

    def test_cjk_title(self):
        self.assertEqual(chunking.heading_level("预算说明"), 1)
        self.assertIsNone(chunking.heading_level("这是一句有标点的正文。"))


class TestHeadingPath(unittest.TestCase):
    def test_markdown_path(self):
        text = "# 论文\n## Methods\n### Dataset\n这是数据集描述。"
        chunks = chunking.chunk_text(text)
        ch = next(c for c in chunks if "数据集" in c.text)
        self.assertEqual(ch.heading, "Dataset")
        self.assertEqual(ch.heading_level, 3)
        self.assertEqual(ch.heading_path, ("论文", "Methods", "Dataset"))

    def test_sibling_heading_replaces(self):
        text = "## Methods\n方法正文。\n## Results\n结果正文。"
        chunks = chunking.chunk_text(text)
        results_chunk = next(c for c in chunks if "结果正文" in c.text)
        self.assertEqual(results_chunk.heading, "Results")
        self.assertEqual(results_chunk.heading_path, ("Results",))

    def test_stack_threaded_across_calls(self):
        stack: list[tuple[int, str]] = []
        chunking.chunk_text("## Methods\n方法正文。", heading_stack=stack)
        chunks = chunking.chunk_text("这是跨部分的正文。", heading_stack=stack)
        ch = next(c for c in chunks if "跨部分" in c.text)
        self.assertEqual(ch.heading, "Methods")
        self.assertEqual(ch.heading_path, ("Methods",))


class TestDocxStyle(unittest.TestCase):
    def test_style_to_level(self):
        self.assertEqual(knowledge._docx_heading_level("Heading1"), 1)
        self.assertEqual(knowledge._docx_heading_level("Heading 3"), 3)
        self.assertEqual(knowledge._docx_heading_level("标题 2"), 2)
        self.assertIsNone(knowledge._docx_heading_level("Normal"))
        self.assertIsNone(knowledge._docx_heading_level(""))


class TestStructureStorage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=r"D:\Develop\Pycharm\AgentFlow")
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.tmp) / "a.sqlite3"
        store.init()
        os.environ.pop("AGENTFLOW_MODEL_API_KEY", None)

    def tearDown(self):
        store.DB_PATH = self.original

    def test_chunks_store_heading_level_and_path(self):
        knowledge.add_document(None, "paper.txt",
                               "# 论文\n## 方法\n### 数据集\n这是数据描述。".encode())
        row = store.one("SELECT heading,heading_level,heading_path FROM chunks "
                        "WHERE body LIKE '%数据描述%'")
        self.assertEqual(row["heading"], "数据集")
        self.assertEqual(row["heading_level"], 3)
        self.assertEqual(json.loads(row["heading_path"]), ["论文", "方法", "数据集"])


class _FakeMarkdownResult:
    @property
    def markdown(self):
        return {"markdown_texts": "# 标题\n这是正文。", "markdown_images": {}}


class TestLayoutStructure(unittest.TestCase):
    def setUp(self):
        self._saved = knowledge._structure_unavailable
        knowledge._structure_unavailable = False

    def tearDown(self):
        knowledge._structure_unavailable = self._saved

    def test_extract_markdown_from_property(self):
        self.assertEqual(knowledge._extract_markdown(_FakeMarkdownResult()),
                         "# 标题\n这是正文。")

    def test_extract_markdown_from_plain_dict(self):
        self.assertEqual(knowledge._extract_markdown({"markdown": "## x\n内容"}), "## x\n内容")

    def test_pdf_markdown_parts(self):
        pipe = MagicMock()
        pipe.predict.return_value = [_FakeMarkdownResult(), _FakeMarkdownResult()]
        with patch.object(knowledge, "_structure_pipeline", return_value=pipe):
            parts = knowledge._pdf_markdown_parts(b"%PDF-1.4 fake")
        self.assertEqual(parts, [("page 1", "# 标题\n这是正文。"),
                                 ("page 2", "# 标题\n这是正文。")])

    def test_pdf_markdown_unavailable_sets_flag(self):
        with patch.object(knowledge, "_structure_pipeline", side_effect=ImportError("no paddle")):
            self.assertIsNone(knowledge._pdf_markdown_parts(b"%PDF"))
        self.assertTrue(knowledge._structure_unavailable)
        # second call short-circuits without touching the pipeline again
        self.assertIsNone(knowledge._pdf_markdown_parts(b"%PDF"))

    def test_parse_pdf_prefers_structure_model(self):
        with patch.object(knowledge, "_pdf_markdown_parts",
                          return_value=[("page 1", "# 标题\n正文。")]):
            self.assertEqual(knowledge.parse("a.pdf", b"x"),
                             [("page 1", "# 标题\n正文。")])

    def test_parse_pdf_falls_back_to_native_text(self):
        fake_page = MagicMock()
        fake_page.extract_text.return_value = (
            "这是一段超过三十个字符的原生文本内容，用来触发原生提取路径而不是 OCR 分支。")
        fake_reader = MagicMock()
        fake_reader.pages = [fake_page]
        with patch.object(knowledge, "_fitz_markdown_parts", return_value=None), \
                patch.object(knowledge, "_pdf_markdown_parts", return_value=None), \
                patch.object(knowledge, "PdfReader", return_value=fake_reader):
            parts = knowledge.parse("a.pdf", b"%PDF")
        self.assertEqual(parts[0][0], "page 1")
        self.assertIn("原生文本", parts[0][1])

    def test_fitz_markdown_parts(self):
        fake_pymupdf4llm = MagicMock()
        fake_pymupdf4llm.to_markdown.return_value = "# 标题\n正文。"
        with patch.dict("sys.modules", {"pymupdf4llm": fake_pymupdf4llm}):
            parts = knowledge._fitz_markdown_parts(b"%PDF-1.4 fake")
        self.assertEqual(parts, [("markdown", "# 标题\n正文。")])

    def test_parse_pdf_prefers_fitz_over_structure_model(self):
        with patch.object(knowledge, "_fitz_markdown_parts",
                          return_value=[("markdown", "# 标题\n正文。")]), \
                patch.object(knowledge, "_pdf_markdown_parts") as structure:
            self.assertEqual(knowledge.parse("a.pdf", b"x"),
                             [("markdown", "# 标题\n正文。")])
        structure.assert_not_called()


class TestImportJobs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=r"D:\Develop\Pycharm\AgentFlow")
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.tmp) / "a.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.original

    def test_import_job_lifecycle(self):
        jid = store.create_import("a.txt")
        self.assertEqual(store.list_imports(10)[0]["status"], "pending")
        store.set_import_status(jid, "done", document_id="doc1")
        row = store.list_imports(10)[0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["document_id"], "doc1")

    def test_import_job_failed_records_error(self):
        jid = store.create_import("bad.pdf")
        store.set_import_status(jid, "failed", error="no text")
        row = store.list_imports(10)[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error"], "no text")


class TestSemanticChunking(unittest.TestCase):
    def test_semantic_splits_at_topic_change(self):
        def fake_embed(sentences):
            return [[1.0, 0.0] if "预算" in s else [0.0, 1.0] for s in sentences]
        chunks = chunking.chunk_text_semantic(
            "预算是多少。预算是100元。天气很好。今天下雨。", embed=fake_embed)
        self.assertEqual(len(chunks), 2)
        self.assertIn("预算", chunks[0].text)
        self.assertIn("天气", chunks[1].text)

    def test_semantic_keeps_heading_path(self):
        def fake_embed(sentences):
            return [[1.0, 0.0] if "预算" in s else [0.0, 1.0] for s in sentences]
        text = "# 财务\n预算是多少。预算是100元。\n# 天气\n今天下雨。"
        chunks = chunking.chunk_text_semantic(text, embed=fake_embed)
        budget = next(c for c in chunks if "预算" in c.text)
        self.assertEqual(budget.heading, "财务")
        self.assertEqual(budget.heading_level, 1)


class TestSameSectionExpansion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=r"D:\Develop\Pycharm\AgentFlow")
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.tmp) / "a.sqlite3"
        store.init()

    def tearDown(self):
        store.DB_PATH = self.original

    def test_neighbors_share_heading(self):
        doc_id = store.new_id()
        store.run("INSERT INTO documents(id,name,body,access_level) VALUES(?,?,?,'public')",
                  (doc_id, "doc", "body"))
        for i, heading in enumerate(["A节", "A节", "B节", "B节"]):
            store.run("INSERT INTO chunks(id,document_id,location,body,heading,start,end,body_seg,heading_level,heading_path) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (store.new_id(), doc_id, f"char {i*100}", f"内容{i}", heading,
                       i*100, i*100+10, "", 1, f'["{heading}"]'))
        chunk = store.one("SELECT id,document_id,start,heading FROM chunks WHERE heading='A节' ORDER BY start LIMIT 1")
        neighbors = knowledge._neighbors(chunk["document_id"], chunk["id"], chunk["start"], chunk["heading"])
        self.assertTrue(neighbors)
        self.assertTrue(all(n["heading"] == "A节" for n in neighbors))


if __name__ == "__main__":
    unittest.main()
