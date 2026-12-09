# -*- coding: utf-8 -*-
"""Agentic search tests: query rewrite, evidence sufficiency, gap loop, degradation."""

import os
import unittest
from unittest.mock import patch

from agentflow.retrieval import agentic


class TestRewrite(unittest.TestCase):
    def test_rewrite_returns_variants(self):
        with patch.dict(os.environ, {"AGENTFLOW_MODEL_API_KEY": "k"}), \
             patch("agentflow.runtime.gateway.model",
                   return_value='["预算", "budget amount", "cost"]'):
            self.assertEqual(agentic.rewrite_query("预算是多少"), ["预算", "budget amount", "cost"])

    def test_rewrite_falls_back_on_bad_json(self):
        with patch.dict(os.environ, {"AGENTFLOW_MODEL_API_KEY": "k"}), \
             patch("agentflow.runtime.gateway.model", return_value="不是 JSON"):
            self.assertEqual(agentic.rewrite_query("预算"), ["预算"])


class TestAssess(unittest.TestCase):
    def test_assess_returns_gaps(self):
        evidence = [{"document": "d", "location": "l", "body": "x"}]
        with patch.dict(os.environ, {"AGENTFLOW_MODEL_API_KEY": "k"}), \
             patch("agentflow.runtime.gateway.model",
                   return_value='{"sufficient": false, "gaps": ["儿童剂量", "禁忌"]}'):
            v = agentic.assess_sufficiency("剂量", evidence)
        self.assertFalse(v["sufficient"])
        self.assertEqual(v["gaps"], ["儿童剂量", "禁忌"])


class TestSearchDeep(unittest.TestCase):
    def test_degrades_to_plain_search_without_key(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENTFLOW_MODEL_API_KEY", None)
            with patch("agentflow.retrieval.agentic.knowledge.search", return_value=["fallback"]):
                self.assertEqual(agentic.search_deep("预算"), ["fallback"])

    def test_gap_loop_merges(self):
        gap_hit = {"id": "1", "document": "d", "location": "l", "body": "cost", "rank": 0.9}
        with patch.dict(os.environ, {"AGENTFLOW_MODEL_API_KEY": "k"}), \
             patch("agentflow.runtime.gateway.model",
                   side_effect=['["预算"]', '{"sufficient": false, "gaps": ["cost"]}']), \
             patch("agentflow.retrieval.agentic.knowledge.search",
                   side_effect=[[], [gap_hit]]):
            result = agentic.search_deep("预算")
        self.assertEqual(result, [gap_hit])


if __name__ == "__main__":
    unittest.main()
