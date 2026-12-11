"""Deterministic cross-document evidence conflict detection.

Catches the accident scenario a free-form Writer prompt tends to silently
resolve: two sources that discuss the same measured quantity but disagree on
the number, date or version. Pure rules (no model call), so the signal is
reproducible, cheap, and can be emitted as an event *before* generation.

The unit of comparison is a ``number + local context`` pair rather than a whole
chunk: a document may legitimately contain many different numbers, so a
disagreement only counts as a conflict when the local word windows around two
different values share at least two content words (i.e. they talk about the
same thing).
"""

from __future__ import annotations

import re
from itertools import combinations

_NUMBER = re.compile(
    r"(?<![A-Za-z0-9])\d[\d,]*(?:\.\d+)?\s*"
    r"(?:%|％|万|亿|千|元|美元|欧元|人|次|个|件|年|月|日|天|小时|分钟|"
    r"mg|g|kg|km|mm|cm|m|percent|percentage)?",
    re.IGNORECASE,
)
_DATE = re.compile(r"\b\d{4}\s*[-/年.]\s*\d{1,2}(?:\s*[-/月.]\s*\d{1,2})?")
_VERSION = re.compile(r"\b[vV]?\d+\.\d+(?:\.\d+)?\b")
_WORD = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z]{3,}")
_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "has", "have", "not", "but", "its", "into", "than", "then", "also",
    "一个", "一些", "这个", "那个", "可以", "进行", "使用", "以及", "或者",
    "没有", "其中", "通过", "根据", "我们", "他们", "内容", "相关", "如下",
}
_WINDOW = 26


def _normalize(value: str) -> str:
    """Canonical numeric form so '1,000' and '1000' compare equal."""
    return re.sub(r"\s+", "", value).replace(",", "").lower()


def _words(text: str) -> frozenset[str]:
    return frozenset(w.lower() for w in _WORD.findall(text) if w.lower() not in _STOPWORDS)


def _facts(hit: dict) -> dict:
    body = str(hit.get("body") or "")
    numbers: list[tuple[str, frozenset[str]]] = []
    for match in _NUMBER.finditer(body):
        window = body[max(0, match.start() - _WINDOW): min(len(body), match.end() + _WINDOW)]
        numbers.append((_normalize(match.group()), _words(window)))
    dates = [(_normalize(m.group()), _words(body[max(0, m.start() - _WINDOW):m.end() + _WINDOW]))
             for m in _DATE.finditer(body)]
    versions = [(_normalize(m.group()), _words(body[max(0, m.start() - _WINDOW):m.end() + _WINDOW]))
                for m in _VERSION.finditer(body)]
    return {
        "document": hit.get("document") or "",
        "document_id": hit.get("document_id") or "",
        "location": hit.get("location") or "",
        "numbers": numbers,
        "dates": dates,
        "versions": versions,
    }


def _topic(shared: set[str]) -> str:
    return sorted(shared, key=lambda w: (-len(w), w))[0] if shared else "同一指标"


def detect(hits: list[dict]) -> list[dict]:
    """Return deterministic conflicts found across evidence from different docs.

    Each entry: ``{type, topic, shared_terms, values: [{value, document,
    location, document_id}]}``. An empty list means no contradiction was found.
    """
    facts = [_facts(h) for h in hits if (h.get("body") or "").strip()]
    found: list[dict] = []
    seen: set[tuple] = set()
    kinds = (("numeric", "numbers"), ("date", "dates"), ("version", "versions"))
    for left, right in combinations(facts, 2):
        if left["document_id"] and left["document_id"] == right["document_id"]:
            continue
        for kind, key in kinds:
            for lvalue, lwords in left[key]:
                for rvalue, rwords in right[key]:
                    if lvalue == rvalue:
                        continue
                    shared = set(lwords) & set(rwords)
                    if len(shared) < 2:
                        continue
                    topic = _topic(shared)
                    signature = (kind, topic, tuple(sorted((lvalue, rvalue))))
                    if signature in seen:
                        continue
                    seen.add(signature)
                    found.append({
                        "type": kind,
                        "topic": topic,
                        "shared_terms": sorted(shared)[:6],
                        "values": [
                            {"value": lvalue, "document": left["document"],
                             "location": left["location"], "document_id": left["document_id"]},
                            {"value": rvalue, "document": right["document"],
                             "location": right["location"], "document_id": right["document_id"]},
                        ],
                    })
    return found


def format_for_prompt(conflicts: list[dict]) -> str:
    """Render conflicts as an explicit instruction for the Writer."""
    if not conflicts:
        return ""
    lines = ["检测到以下确定性证据冲突，必须并列呈现并明确指出，不要擅自选择其一："]
    for item in conflicts[:6]:
        values = "，".join(
            f"{v['document']}（{v['location']}）为 {v['value']}" for v in item["values"]
        )
        lines.append(f"- [{item['type']}] {item['topic']}：{values}")
    return "\n".join(lines)
