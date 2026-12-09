"""Structure-aware chunking.

Line-aware heading detection plus sentence-boundary chunking with overlap and
parent offsets. Replaces the naive fixed `text[offset:offset+1000]` window: chunks
land on sentence boundaries, carry their nearest section heading, and record
(start, end) offsets so retrieval can expand to adjacent chunks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_SENT_END = re.compile(r"(?<=[。！？；!?;])")
_HEADING = re.compile(r"^(#{1,6}\s+|\d+(\.\d+)*[.、]\s*)")
_CJK = re.compile(r"[\u4e00-\u9fff]")


@dataclass
class Chunk:
    text: str
    location: str        # e.g. "page 3, char 401"
    heading: str = ""    # nearest section title / heading
    start: int = 0       # char offset within the part
    end: int = 0


def _split_sentences(text: str) -> list[str]:
    raw = _SENT_END.split(text)
    sentences: list[str] = []
    buffer = ""
    for piece in raw:
        buffer += piece
        if piece and piece[-1] in "。！？；!?;":
            sentences.append(buffer)
            buffer = ""
    if buffer.strip():
        sentences.append(buffer)
    return sentences


def looks_like_heading(line: str) -> bool:
    line = line.strip()
    if not line or len(line) > 60:
        return False
    if _HEADING.match(line):
        return True
    # A CJK title: Chinese text without sentence-ending punctuation (e.g. 预算说明).
    if _CJK.search(line) and not any(ch in line for ch in "。！？；!?;，,："):
        return True
    # A "label:" style heading.
    if line.endswith(("：", ":")):
        return True
    return False


def chunk_text(text: str, location: str = "", max_chars: int = 500,
               overlap: int = 80) -> list[Chunk]:
    """Line-aware heading detection + sentence-boundary chunking with overlap."""
    chunks: list[Chunk] = []
    current: list[str] = []
    current_len = 0
    heading = ""
    base = 0

    def flush(with_overlap: bool) -> None:
        nonlocal current, current_len, base
        value = "".join(current).strip()
        if not value:
            current, current_len = [], 0
            return
        chunks.append(Chunk(value, location, heading, base, base + len(value)))
        base += len(value)
        if with_overlap:
            keep: list[str] = []
            keep_len = 0
            for prev in reversed(current):
                if keep_len + len(prev) > overlap:
                    break
                keep.append(prev)
                keep_len += len(prev)
            current = list(reversed(keep))
            current_len = keep_len
            base -= keep_len
        else:
            current, current_len = [], 0

    for line in text.split("\n"):
        if looks_like_heading(line):
            flush(with_overlap=False)
            heading = line.strip().rstrip("：:# ").strip()
            continue
        for sentence in _split_sentences(line):
            if not sentence.strip():
                continue
            if current and current_len + len(sentence) > max_chars:
                flush(with_overlap=True)
            current.append(sentence)
            current_len += len(sentence)
    value = "".join(current).strip()
    if value:
        chunks.append(Chunk(value, location, heading, base, base + len(value)))
    return chunks
