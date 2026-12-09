# -*- coding: utf-8 -*-
"""Hybrid RAG unit tests: chunking, jieba segmentation, vector, RRF, BM25 fallback."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from agentflow.persistence import store
from agentflow.retrieval import chunking, knowledge, vector


class TestChunking(unittest.TestCase):
    def test_sentence_boundary_and_overlap(self):
        text = "第一句是预算说明。第二句是成本分析。第三句是结论。"
        chunks = chunking.chunk_text(text, max_chars=12, overlap=6)
        self.assertTrue(chunks)
        # Chunks must not exceed max_chars by more than one sentence.
        for ch in chunks:
            self.assertLessEqual(len(ch.text), 12 + 20)

    def test_heading_detected(self):
        text = "预算说明\n这是正文内容，包含很多细节。"
        chunks = chunking.chunk_text(text)
        self.assertTrue(any(ch.heading == "预算说明" for ch in chunks))

    def test_offsets_monotonic(self):
        text = "。".join(f"这是第{i}句话，包含预算和成本信息" for i in range(20)) + "。"
        chunks = chunking.chunk_text(text, max_chars=60, overlap=15)
        self.assertTrue(chunks)
        self.assertEqual(chunks[0].start, 0)
        self.assertTrue(all(chunks[i].start <= chunks[i + 1].start for i in range(len(chunks) - 1)))


class TestSegment(unittest.TestCase):
    def test_compound_word_split(self):
        toks = knowledge.segment("项目预算表")
        self.assertIn("预算", toks)  # search-mode splits 预算表 -> 预算 + 表

    def test_ascii_kept(self):
        toks = knowledge.segment("预算 is 100 yuan")
        self.assertIn("预算", toks)
        self.assertIn("100", toks)
        self.assertIn("yuan", toks)


class TestVector(unittest.TestCase):
    def test_roundtrip(self):
        v = [1.0, 0.0, -1.0]
        self.assertEqual(vector.unpack(vector.pack(v)).tolist(), [1.0, 0.0, -1.0])

    def test_cosine_topk(self):
        q = np.array([1.0, 0.0])
        m = np.array([[1.0, 0.0], [0.0, 1.0], [0.9, 0.1]])
        top = vector.cosine_topk(q, m, ["a", "b", "c"], k=2)
        self.assertEqual(top[0][0], "a")  # most similar


class TestRRF(unittest.TestCase):
    def test_fusion_orders_and_dedups(self):
        bm = [{"id": "1", "rank": 0.0}, {"id": "2", "rank": 0.0}]
        vec = [{"id": "2", "rank": 0.0}, {"id": "3", "rank": 0.0}]
        fused = knowledge._rrf(bm, vec)
        ids = [h["id"] for h in fused]
        self.assertEqual(len(ids), 3)  # dedup
        self.assertEqual(ids[0], "2")  # present in both lists


class TestHybridSearch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=r"D:\Develop\Pycharm\AgentFlow")
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.tmp) / "a.sqlite3"
        store.init()
        self.api_key = os.environ.pop("AGENTFLOW_MODEL_API_KEY", None)

    def tearDown(self):
        store.DB_PATH = self.original
        if self.api_key:
            os.environ["AGENTFLOW_MODEL_API_KEY"] = self.api_key

    def test_bm25_fallback_without_embedding(self):
        knowledge.add_document(None, "notes.txt", "项目计划包含月度审查和预算表。".encode())
        hits = knowledge.search("预算")
        self.assertTrue(hits)
        self.assertIn("预算", hits[0]["body"])

    def test_chinese_subword_matches(self):
        knowledge.add_document(None, "notes.txt", "华为云开发者社区提供检索服务。".encode())
        self.assertTrue(knowledge.search("开发者"))


if __name__ == "__main__":
    unittest.main()
