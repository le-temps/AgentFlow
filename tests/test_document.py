"""Document tool tests."""

import tempfile
from pathlib import Path

import pytest

from agentflow.retrieval import document


def test_read_write_text_roundtrip():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "note.txt"
        document.write_document(str(path), "hello\nworld")
        assert document.read_document(str(path)) == "hello\nworld"


def test_read_write_docx_roundtrip():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "out.docx"
        document.write_document(str(path), "第一行\n第二行")
        text = document.read_document(str(path))
        assert "第一行" in text
        assert "第二行" in text


def test_read_document_rejects_unsupported_extension():
    with pytest.raises(ValueError):
        document.read_document("file.pdf")
