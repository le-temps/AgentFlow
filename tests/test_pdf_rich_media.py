"""Figures/tables/formulas in parsed Markdown (local OCR, no network)."""

import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "backend" / "src"
import sys
sys.path.insert(0, str(SRC))

from agentflow.retrieval import knowledge, pdf_layout  # noqa: E402


class RichMarkdownTest(unittest.TestCase):
    def test_element_markdown_figure_with_image(self):
        text = knowledge.element_markdown(
            {"kind": "figure", "label": "图 3-1", "body": "Multi-Head Attention"},
            "/api/images/abc.png")
        self.assertIn("![图 3-1](/api/images/abc.png)", text)
        self.assertIn("OCR：Multi-Head Attention", text)

    def test_element_markdown_figure_without_image(self):
        text = knowledge.element_markdown({"kind": "figure", "label": "", "body": ""}, None)
        self.assertIn("图片区域（见 PDF 原件）", text)

    def test_element_markdown_table_and_formula(self):
        table = knowledge.element_markdown({"kind": "table", "label": "表 1", "body": "| a | b |"})
        self.assertIn("| a | b |", table)
        formula = knowledge.element_markdown({"kind": "formula", "body": "E = mc^2"})
        self.assertIn("**公式**", formula)
        self.assertIn("E = mc^2", formula)
        self.assertEqual(knowledge.element_markdown({"kind": "footnote", "body": "x"}), "")

    def test_enrich_parts_groups_by_page(self):
        parts = [("page 1", "intro"), ("page 2", "body")]
        elements = [
            {"kind": "figure", "page": 2, "label": "图1", "body": ""},
            {"kind": "table", "page": 2, "label": "表1", "body": "| x |"},
            {"kind": "figure", "page": 1, "label": "图0", "body": ""},
        ]
        with patch.object(knowledge, "extract_image_asset", return_value=None):
            result = knowledge.enrich_parts_with_elements(b"pdf", parts, elements)
        self.assertEqual(len(result), 2)
        self.assertIn("图0", result[0][1])
        self.assertIn("图1", result[1][1])
        self.assertIn("| x |", result[1][1])

    def test_local_ocr_skips_tiny_regions(self):
        elements = [{"kind": "figure", "page": 1, "bbox": [0, 0, 50, 35], "body": ""}]
        with patch.object(pdf_layout, "_local_ocr_engine", side_effect=AssertionError("should not init")):
            out = pdf_layout.describe_with_local_ocr(b"pdf", elements)
        self.assertEqual(out[0]["body"], "")

    def test_clean_picture_text_removes_html_artefacts(self):
        raw = ("text\n<!-- Start of picture text -->\nN<br>p(x) ≈ \ufffd p(z)<br>"
               "<!-- End of picture text -->\nafter")
        out = knowledge.clean_picture_text(raw)
        self.assertNotIn("picture text", out)
        self.assertNotIn("<br", out)
        self.assertNotIn("\ufffd", out)
        self.assertIn("∑", out)
        self.assertIn("公式（图片内文本）", out)
        self.assertIn("p(x) ≈ ∑ p(z)", out)

    def test_clean_picture_text_labels_figure_labels(self):
        raw = ("<!-- Start of picture text -->\nMulti-Head Attention<br>Feed Forward<br>"
               "Layer Norm<!-- End of picture text -->")
        out = knowledge.clean_picture_text(raw)
        self.assertIn("图中文字（图片内文本）", out)
        self.assertNotIn("**公式**", out)

    def test_clean_picture_text_keeps_plain_text(self):
        raw = "# Title\n\nJust normal markdown | table"
        self.assertEqual(knowledge.clean_picture_text(raw), raw)


if __name__ == "__main__":
    unittest.main()
