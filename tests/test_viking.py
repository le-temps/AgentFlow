# -*- coding: utf-8 -*-
"""VikingRAG tests: section tree, URI access tools, scoped search."""

import os
import tempfile
import unittest
from pathlib import Path

from agentflow.persistence import store
from agentflow.retrieval import knowledge, viking

TEXT = ("# 第一章\n这是第一章的内容。\n## 1.1 节\n1.1节的内容。\n"
        "## 1.2 节\n1.2节的内容。\n# 第二章\n第二章的内容。")


class VikingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=r"D:\Develop\Pycharm\AgentFlow")
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.tmp) / "a.sqlite3"
        store.init()
        os.environ.pop("AGENTFLOW_MODEL_API_KEY", None)  # structure chunking, no abstract
        self.doc = knowledge.add_document(None, "book.txt", TEXT.encode())

    def tearDown(self):
        store.DB_PATH = self.original

    def test_section_tree_built(self):
        by_title = {s["title"]: s for s in store.sections_of(self.doc)}
        self.assertEqual(by_title["第一章"]["level"], 1)
        self.assertEqual(by_title["1.1 节"]["level"], 2)
        self.assertEqual(by_title["1.1 节"]["parent_id"], by_title["第一章"]["id"])
        self.assertEqual(by_title["1.2 节"]["parent_id"], by_title["第一章"]["id"])

    def test_chunks_mapped_to_sections(self):
        row = store.one("SELECT section_id FROM chunks WHERE heading='1.1 节'")
        self.assertIsNotNone(row["section_id"])

    def test_list_root_and_children(self):
        root = viking.list_children(None, self.doc)
        self.assertEqual([r["title"] for r in root], ["第一章", "第二章"])
        first = [s for s in store.sections_of(self.doc) if s["title"] == "第一章"][0]
        kids = viking.list_children(first["id"], self.doc)
        self.assertEqual([k["title"] for k in kids], ["1.1 节", "1.2 节"])

    def test_grep_scoped_to_subtree(self):
        first = [s for s in store.sections_of(self.doc) if s["title"] == "第一章"][0]
        headings = {h["heading"] for h in viking.grep(first["id"], "内容")}
        self.assertIn("1.1 节", headings)
        self.assertNotIn("第二章", headings)

    def test_read_section(self):
        sec = [s for s in store.sections_of(self.doc) if s["title"] == "1.1 节"][0]
        obj = viking.read(sec["id"])
        self.assertEqual(obj["type"], "section")
        self.assertEqual(obj["title"], "1.1 节")
        self.assertEqual(len(obj["chunks"]), 1)

    def test_retrieve_falls_back_without_model(self):
        hits = viking.retrieve("内容")
        self.assertTrue(hits)
        self.assertTrue(all("id" in h for h in hits))


if __name__ == "__main__":
    unittest.main()
