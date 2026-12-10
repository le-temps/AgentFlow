"""Structure-aware chunking.

Markdown-aware heading-level detection plus sentence-boundary chunking with
overlap and parent offsets. Chunks carry their nearest heading, its level, and
the full ancestor path so retrieval can cite ``Methods > 3.1 Dataset`` rather
than a bare char offset. Replaces the naive fixed ``text[offset:offset+1000]``
window and the previous boolean "looks like a heading" heuristic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_SENT_END = re.compile(r"(?<=[。！？；!?;])")
_ATX_HEADING = re.compile(r"^(#{1,6})\s+")
_NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+)*)(?:[.、]\s*|\s+(?=[\u4e00-\u9fff]))")
_CJK = re.compile(r"[\u4e00-\u9fff]")


@dataclass
class Chunk:
    text: str
    location: str            # e.g. "page 3, char 401"
    heading: str = ""        # nearest section title
    start: int = 0           # char offset within the part
    end: int = 0
    heading_level: int = 0   # 1-6 (0 = no heading)
    heading_path: tuple[str, ...] = field(default_factory=tuple)  # ancestor chain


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


def heading_level(line: str) -> int | None:
    """Return the heading level (1-6) of a line, or None if it is not a heading.

    Recognizes markdown ATX (``#``..``######``), decimal-numbered headings
    (``1.`` / ``1.1.`` / ``1.1.1`` -> level 1/2/3), a CJK title without
    sentence-ending punctuation, and a trailing ``:`` label.
    """
    line = line.strip()
    if not line or len(line) > 60:
        return None
    match = _ATX_HEADING.match(line)
    if match:
        return len(match.group(1))
    match = _NUMBERED_HEADING.match(line)
    if match:
        return 1 + match.group(1).count(".")
    if _CJK.search(line) and not any(ch in line for ch in "。！？；!?;，,："):
        return 1
    if line.endswith(("：", ":")):
        return 1
    return None


def looks_like_heading(line: str) -> bool:
    """Backward-compatible boolean wrapper around :func:`heading_level`."""
    return heading_level(line) is not None


def _heading_state(stack: list[tuple[int, str]]) -> tuple[str, int, tuple[str, ...]]:
    if not stack:
        return "", 0, ()
    level, title = stack[-1]
    return title, level, tuple(t for _, t in stack)


def _heading_title(line: str) -> str:
    """Strip the markdown ``#`` prefix and formatting from a title."""
    title = _ATX_HEADING.sub("", line.strip()).strip()
    return title.strip("*`").strip().rstrip("：: ")


def chunk_text(text: str, location: str = "", max_chars: int = 500,
               overlap: int = 80, heading_stack: list[tuple[int, str]] | None = None) -> list[Chunk]:
    """Split text into chunks, threading a heading stack across calls.

    ``heading_stack`` is mutated in place and shared across parts of one
    document (e.g. pages or paragraphs), so a section detected on page 4 still
    labels chunks on page 5. Chunks land on sentence boundaries, carry their
    nearest heading level and full ancestor path, and record (start, end)
    offsets so retrieval can expand to adjacent chunks.
    """
    chunks: list[Chunk] = []
    current: list[str] = []
    current_len = 0
    stack = heading_stack if heading_stack is not None else []
    base = 0

    def flush(with_overlap: bool) -> None:
        nonlocal current, current_len, base
        value = "".join(current).strip()
        if not value:
            current, current_len = [], 0
            return
        heading, level, path = _heading_state(stack)
        chunks.append(Chunk(value, location, heading, base, base + len(value),
                            heading_level=level, heading_path=path))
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
        level = heading_level(line)
        if level is not None:
            flush(with_overlap=False)
            title = _heading_title(line)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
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
        heading, level, path = _heading_state(stack)
        chunks.append(Chunk(value, location, heading, base, base + len(value),
                            heading_level=level, heading_path=path))
    return chunks
