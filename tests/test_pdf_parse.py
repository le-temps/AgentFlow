"""PDF text extraction and OCR fallback routing."""

import io
import unittest
from unittest.mock import patch

from pypdf import PdfWriter

from agentflow.retrieval import knowledge


class PDFParseTest(unittest.TestCase):
    def _pdf(self):
        writer = PdfWriter()
        writer.add_blank_page(width=300, height=300)
        output = io.BytesIO()
        writer.write(output)
        return output.getvalue()

    def test_blank_scan_uses_ocr_and_keeps_page_number(self):
        with patch.object(knowledge, "_fitz_markdown_parts", return_value=None), \
                patch.object(knowledge, "_pdf_markdown_parts", return_value=None), \
                patch.object(knowledge, "_ocr_page", return_value="预算 100 元") as ocr:
            parts = knowledge.parse("scan.pdf", self._pdf())
        self.assertEqual(parts, [("page 1 (OCR)", "预算 100 元")])
        ocr.assert_called_once()

    def test_missing_ocr_reports_actionable_error(self):
        with patch.object(knowledge, "_fitz_markdown_parts", return_value=None), \
                patch.object(knowledge, "_pdf_markdown_parts", return_value=None), \
                patch.object(knowledge, "_ocr_page", side_effect=RuntimeError("安装 OCR 依赖")):
            with self.assertRaisesRegex(RuntimeError, "安装 OCR 依赖"):
                knowledge.parse("scan.pdf", self._pdf())


if __name__ == "__main__":
    unittest.main()
