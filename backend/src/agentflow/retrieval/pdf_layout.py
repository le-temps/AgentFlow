"""Explicit PDF typing and layout-element extraction.

Replaces the implicit "page text < 30 chars => OCR" heuristic with a recorded
document type, and materializes tables, figures, captions, footnotes, headers,
footers and formula regions as addressable metadata (``document_elements``).

Figure/table/formula regions are described locally by RapidOCR (small ONNX
model, already installed) so the Markdown body stays useful without any API
call. ``AGENTFLOW_VLM_MODEL`` optionally upgrades those descriptions with a
vision model when configured; any failure degrades gracefully and never blocks
import.
"""

from __future__ import annotations

import base64
import io
import os
import re
from collections import Counter
from functools import lru_cache

import pymupdf

# Ignore tiny inline icons/math glyphs: OCR on ~50x35px crops only produces
# noise (C, T, [SEP]) and dominates import time. Real figures are >= ~20k pt^2.
_MIN_OCR_AREA_PT2 = 20000

_CAPTION = re.compile(
    r"^\s*(?P<label>(?:图|表|Figure|Fig\.?|Table)\s*\d+(?:[.-]\d+)?)\s*"
    r"[：:.\-—]?\s*(?P<body>.{0,240})", re.IGNORECASE)
_FOOTNOTE_START = re.compile(r"^\s*(?:\[\d+\]|\(\d+\)|[①②③④⑤⑥⑦⑧⑨⑩]|\*|注[：:]|Note[：:])")
_MATH_HINT = re.compile(r"\\(?:frac|sum|int|sqrt|alpha|beta|times|cdot)|\b(?:sum|int)\b")
_MATH_SYMBOL = re.compile(r"[=≈≤≥∑∫±×÷∞√^_]")
_TEXT_THRESHOLD = 30


def _open(content: bytes):
    return pymupdf.open(stream=content, filetype="pdf")


def _page_text(page) -> str:
    try:
        return page.get_text("text") or ""
    except Exception:
        return ""


def classify(content: bytes) -> dict:
    """Record an explicit PDF type plus the counts that justify it."""
    try:
        doc = _open(content)
    except Exception as exc:
        return {"type": "unknown", "pages": 0, "reason": str(exc)[:200]}
    pages = len(doc)
    text_pages = image_pages = table_pages = 0
    image_count = drawing_count = table_count = 0
    for page in doc:
        text = _page_text(page)
        if len(text.strip()) >= _TEXT_THRESHOLD:
            text_pages += 1
        try:
            images = page.get_images(full=True)
            image_count += len(images)
            if images:
                image_pages += 1
            drawing_count += len(page.get_drawings())
        except Exception:
            pass
        try:
            tables = list(page.find_tables().tables)
            table_count += len(tables)
            if tables:
                table_pages += 1
        except Exception:
            pass
    doc.close()
    if pages == 0:
        pdf_type = "unknown"
    elif text_pages == 0:
        pdf_type = "scanned"
    elif text_pages < pages:
        pdf_type = "mixed"
    elif table_pages or image_count >= pages or image_pages >= max(1, pages // 2):
        pdf_type = "layout-heavy"
    else:
        pdf_type = "text"
    return {
        "type": pdf_type, "pages": pages, "text_pages": text_pages,
        "scanned_pages": pages - text_pages, "image_pages": image_pages,
        "table_pages": table_pages, "image_count": image_count,
        "drawing_count": drawing_count, "table_count": table_count,
        "confidence": round(text_pages / pages, 3) if pages else 0.0,
    }


def _spans(page):
    """Yield (text, size, bbox) for every text span on a page."""
    try:
        data = page.get_text("dict")
    except Exception:
        return []
    out = []
    for block in data.get("blocks") or []:
        if block.get("type") != 0:
            continue
        for line in block.get("lines") or []:
            for span in line.get("spans") or []:
                text = (span.get("text") or "").strip()
                if text:
                    out.append((text, float(span.get("size") or 0), tuple(span.get("bbox") or ())))
    return out


def _main_font_size(spans) -> float:
    sizes = [round(s, 1) for _, s, _ in spans if s > 0]
    return Counter(sizes).most_common(1)[0][0] if sizes else 10.0


def _bbox_list(bbox) -> list[float]:
    return [round(float(v), 2) for v in bbox] if bbox else []


def extract_elements(content: bytes) -> list[dict]:
    """Return layout elements as ``{page, kind, label, body, bbox, source}``."""
    try:
        doc = _open(content)
    except Exception:
        return []
    elements: list[dict] = []
    repeated_edges: Counter = Counter()
    for page_no, page in enumerate(doc, start=1):
        height = page.rect.height or 1.0
        width = page.rect.width or 1.0
        spans = _spans(page)
        main_size = _main_font_size(spans)
        # Captions (also used to label tables/figures).
        captions: list[tuple[int, str, str, list]] = []
        for text, _size, bbox in spans:
            match = _CAPTION.match(text)
            if match:
                label = re.sub(r"\s+", " ", match.group("label")).strip()
                kind = "figure" if re.match(r"图|Fig", label, re.I) else "table"
                captions.append((page_no, kind, label, _bbox_list(bbox)))
                elements.append({"page": page_no, "kind": "caption", "label": label,
                                 "body": match.group("body").strip(), "bbox": _bbox_list(bbox),
                                 "source": "text"})
        # Tables (pymupdf table finder).
        try:
            tables = list(page.find_tables().tables)
        except Exception:
            tables = []
        for i, table in enumerate(tables):
            label = next((c[2] for c in captions
                          if c[0] == page_no and c[1] == "table"), f"表 {page_no}-{i + 1}")
            try:
                rows = table.extract()
                body = "\n".join("| " + " | ".join(str(cell or "") for cell in row) + " |"
                                 for row in rows)
            except Exception:
                body = ""
            elements.append({"page": page_no, "kind": "table", "label": label,
                             "body": body[:2000], "bbox": _bbox_list(getattr(table, "bbox", ())),
                             "source": "table_finder"})
        # Embedded images / figure regions.
        try:
            image_blocks = [b for b in (page.get_text("dict").get("blocks") or [])
                            if b.get("type") == 1]
        except Exception:
            image_blocks = []
        for i, block in enumerate(image_blocks):
            label = next((c[2] for c in captions
                          if c[0] == page_no and c[1] == "figure"), f"图 {page_no}-{i + 1}")
            elements.append({"page": page_no, "kind": "figure", "label": label,
                             "body": "", "bbox": _bbox_list(block.get("bbox")),
                             "source": "image_block"})
        # Formula-like text spans.
        for text, _size, bbox in spans:
            symbols = len(_MATH_SYMBOL.findall(text))
            if (_MATH_HINT.search(text) or (symbols >= 2 and "=" in text)
                    or (symbols >= 3 and len(text) < 120)):
                elements.append({"page": page_no, "kind": "formula", "label": "",
                                 "body": text[:400], "bbox": _bbox_list(bbox),
                                 "source": "text_heuristic"})
        # Footnotes: small font near the bottom, with a footnote marker.
        for text, size, bbox in spans:
            if bbox and (bbox[1] / height) > 0.78 and size < main_size * 0.92 \
                    and _FOOTNOTE_START.match(text):
                elements.append({"page": page_no, "kind": "footnote", "label": "",
                                 "body": text[:400], "bbox": _bbox_list(bbox),
                                 "source": "text_heuristic"})
        # Running headers / footers: short edge text repeated across pages.
        for text, _size, bbox in spans:
            if not bbox or len(text) > 100:
                continue
            top = bbox[1] / height
            bottom = bbox[3] / height
            if top < 0.09:
                repeated_edges[("header", re.sub(r"\s+", " ", text))] += 1
            elif bottom > 0.91:
                repeated_edges[("footer", re.sub(r"\s+", " ", text))] += 1
    doc.close()
    for (kind, text), count in repeated_edges.items():
        if count >= 2:
            elements.append({"page": 0, "kind": kind, "label": "",
                             "body": text, "bbox": [], "source": f"repeated_{count}_pages"})
    return elements


@lru_cache(maxsize=1)
def _local_ocr_engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


def _element_image(content: bytes, element: dict, dpi: int = 150):
    """Render one element's clip region to a PIL Image, or None if invalid."""
    from PIL import Image
    bbox = element.get("bbox") or []
    page_no = int(element.get("page") or 0)
    if len(bbox) != 4 or page_no < 1:
        return None
    try:
        doc = _open(content)
        try:
            if page_no > doc.page_count:
                return None
            pix = doc[page_no - 1].get_pixmap(clip=pymupdf.Rect(bbox), dpi=dpi)
            return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        finally:
            doc.close()
    except Exception:
        return None


def describe_with_local_ocr(content: bytes, elements: list[dict]) -> list[dict]:
    """Describe figure/formula regions locally with RapidOCR (no network).

    Only regions with meaningful area are scanned; the recognized text is
    appended to ``element['body']`` and tagged ``source``. Tables already carry
    structured text from ``find_tables`` and are skipped unless empty.
    """
    targets = [e for e in elements if e.get("kind") in {"figure", "formula", "table"}]
    if not targets:
        return elements
    try:
        engine = _local_ocr_engine()
    except Exception:
        return elements  # RapidOCR unavailable: keep structure without text

    from PIL import Image as _Image
    for element in targets:
        bbox = element.get("bbox") or []
        area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) if len(bbox) == 4 else 0
        if element.get("kind") == "table" and element.get("body", "").strip():
            continue
        if area and area < _MIN_OCR_AREA_PT2:
            continue
        image = _element_image(content, element)
        if image is None:
            continue
        try:
            if image.width > 1280:
                ratio = 1280 / image.width
                image = image.resize((1280, int(image.height * ratio)))
            result, _ = engine(__import__("numpy").array(image))
        except Exception:
            continue
        text = "\n".join(item[1] for item in (result or []) if item[1] and item[1].strip())
        if text.strip():
            element["body"] = ((element.get("body") or "") + "\n" + text).strip()[:2000]
            element["source"] = element.get("source", "") + "+rapidocr"
    return elements


def describe_with_vlm(content: bytes, elements: list[dict]) -> list[dict]:
    """Optionally upgrade figure/formula/table descriptions with a vision model."""
    model_name = os.getenv("AGENTFLOW_VLM_MODEL")
    if not model_name:
        return elements
    from agentflow.runtime import gateway
    try:
        doc = _open(content)
    except Exception:
        return elements
    for element in elements:
        if element.get("kind") not in {"figure", "formula", "table"} or not element.get("bbox"):
            continue
        try:
            page = doc[max(0, element["page"] - 1)]
            rect = pymupdf.Rect(element["bbox"])
            pixmap = page.get_pixmap(clip=rect, dpi=140)
            image = base64.b64encode(pixmap.tobytes("png")).decode("ascii")
            prompt = ("这是文档中的一个" + element["kind"] + "区域。请用中文简要描述其中的内容、"
                      "关键数值与结论，不要臆测看不清的部分。只输出描述本身。")
            description = gateway.vision(prompt, [image], model_name=model_name)
            element["body"] = ((element.get("body") or "") + "\n" + description).strip()[:2000]
            element["vlm"] = "ok"
        except Exception as exc:
            element["vlm"] = "failed"
            element["vlm_error"] = str(exc)[:200]
    doc.close()
    return elements


def analyze(content: bytes) -> tuple[dict, list[dict]]:
    """One-call entry point used by ``knowledge.add_document``.

    Local OCR always runs first (cheap, offline). A configured vision model is
    then used only to enrich the regions RapidOCR already described.
    """
    meta = classify(content)
    elements = extract_elements(content)
    if meta.get("type") in {"layout-heavy", "mixed"} or elements:
        elements = describe_with_local_ocr(content, elements)
        elements = describe_with_vlm(content, elements)
    return meta, elements


def image_element(content: bytes, element: dict, dpi: int = 150) -> bytes | None:
    """Render an element region to PNG bytes for inline display in the reader."""
    image = _element_image(content, element, dpi=dpi)
    if image is None:
        return None
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
