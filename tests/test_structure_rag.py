# -*- coding: utf-8 -*-
"""Structure-aware RAG tests: markdown heading levels, paths, DOCX styles, storage."""

import json
import os
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
