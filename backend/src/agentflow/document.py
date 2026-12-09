"""Office/document tools, ported from DSH `document` package (reduced).

Reads and writes txt/md/docx; docx text extraction and the minimal docx writer
use the zipfile + ElementTree approach already used by AgentFlow's knowledge
parser, so no python-docx dependency is needed. xlsx/pptx and format conversion
from DSH's document package are intentionally omitted.
"""

from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".py", ".json", ".csv", ".yaml", ".yml", ".log"}


def _docx_text(path: Path) -> str:
    with ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    return "\n".join(
        "".join(node.text or "" for node in paragraph.iter(W_NS + "t"))
        for paragraph in root.iter(W_NS + "p"))


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def _write_docx(path: Path, text: str) -> None:
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     '<Override PartName="/word/document.xml" '
                     'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                     '</Types>')
    paragraphs = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{_escape(line)}</w:t></w:r></w:p>'
        for line in text.splitlines() or [""])
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:body>{paragraphs}</w:body></w:document>')
    with ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("word/document.xml", document)


def read_document(path: str) -> str:
    """Read a txt/md/docx file and return its text content."""
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix == ".docx":
        return _docx_text(file_path)
    if suffix in TEXT_SUFFIXES:
        return file_path.read_text(encoding="utf-8", errors="replace")
    raise ValueError("Only txt/md/docx files are supported")


def write_document(path: str, content: str) -> dict:
    """Write text content to a file (docx for .docx, plain UTF-8 otherwise)."""
    file_path = Path(path)
    if file_path.suffix.lower() == ".docx":
        _write_docx(file_path, content)
    else:
        file_path.write_text(content, encoding="utf-8")
    return {"path": str(file_path), "bytes": len(content.encode("utf-8"))}
