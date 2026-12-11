"""Sentence-level claim <-> evidence-span verification.

The existing citation gate proves only that a ``[file, location]`` label points
to a real chunk. This module additionally checks whether the sentence the label
is attached to is actually supported by that chunk's text — the "decorative
citation" and "wrong number with a real citation" failure modes called out in
``evals/REPORT.md``.

Default mode is deterministic (token coverage + exact numeric agreement), so it
costs no model calls and is reproducible. An optional model pass can be enabled
with ``AGENTFLOW_CLAIM_VERIFY_MODEL``; any failure falls back to the rules.
"""

from __future__ import annotations

import json
import os
import re

_CITATION = re.compile(r"\[([^,\]\n]+),\s*([^\]\n]+)\]")
_SENT_END = "。！？；!?;"
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?%?")
_CHAR = re.compile(r"char\s*(\d+)", re.IGNORECASE)
_MARK = re.compile(r"char|page|paragraph|text|markdown|第|页|行", re.IGNORECASE)
_TOKEN = re.compile(r"[A-Za-z]{2,}|\d+(?:\.\d+)?|[\u4e00-\u9fff]+")
_SUPPORT_THRESHOLD = 0.34


def _normalize_number(value: str) -> str:
    return value.replace(",", "").rstrip("%").rstrip("％")


def _tokens(text: str) -> set[str]:
    """ASCII words, numbers, and CJK bigrams (no external tokenizer needed)."""
    out: set[str] = set()
    for match in _TOKEN.finditer(text or ""):
        piece = match.group()
        if piece and ("\u4e00" <= piece[0] <= "\u9fff"):
            for i in range(len(piece) - 1):
                out.add(piece[i:i + 2])
            if len(piece) == 1:
                out.add(piece)
        else:
            out.add(piece.lower())
    return out


def split_claims(text: str) -> list[dict]:
    """Split an answer into claims, attaching trailing citations to each claim."""
    protected = _CITATION.sub(
        lambda m: f"\u0001{m.group(1).strip()}\u0002{m.group(2).strip()}\u0003", text or ""
    )
    pieces = re.split(r"(?<=[。！？；!?;])\s*|\n+", protected)
    claims: list[dict] = []
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        refs = [(a.strip(), b.strip()) for a, b in re.findall(
            r"\u0001([^\u0002]+)\u0002([^\u0003]+)\u0003", piece)]
        clean = re.sub(r"\u0001[^\u0002]+\u0002[^\u0003]+\u0003", "", piece).strip()
        # "Sentence.[ref] Next sentence." splits AFTER the full stop, so the
        # citation lands at the *start* of the next piece. It belongs to the
        # preceding claim, not the following one.
        if refs and clean and claims and piece.startswith("\u0001"):
            claims[-1]["refs"].extend(refs)
            claims.append({"text": clean, "refs": []})
            continue
        if refs and not clean and claims:
            claims[-1]["refs"].extend(refs)
        else:
            claims.append({"text": clean, "refs": refs})
    return [c for c in claims if c["text"] or c["refs"]]


def _location_key(location: str):
    loc = (location or "").strip().lower()
    match = _CHAR.search(loc)
    if not match:
        return (loc, None)
    label = loc[:match.start()].strip(" ,").strip()
    return (label, int(match.group(1)))


def location_matches(cited: str, valid: str) -> bool:
    """Mirror engine._location_matches without importing the orchestrator."""
    cited_label, cited_char = _location_key(cited)
    valid_label, valid_char = _location_key(valid)
    return (cited_char is not None and valid_char == cited_char
            and (not cited_label or cited_label == valid_label))


def claim_supported(claim: str, evidence_body: str) -> tuple[bool, float, str]:
    """Return ``(supported, score, best_evidence_span)`` for one claim.

    A claim containing numbers is unsupported when no evidence sentence carries
    the same normalized numbers — this is what catches a plausible-sounding but
    wrong figure attached to an otherwise genuine citation.
    """
    if not (claim or "").strip() or not (evidence_body or "").strip():
        return False, 0.0, ""
    claim_tokens = _tokens(claim)
    claim_numbers = {_normalize_number(n) for n in _NUMBER.findall(claim)} - {""}
    best_score, best_span = 0.0, ""
    for sentence in re.split(r"(?<=[。！？；!?;])\s*|\n+", evidence_body):
        sentence = sentence.strip()
        if not sentence:
            continue
        overlap = len(claim_tokens & _tokens(sentence)) / max(1, len(claim_tokens))
        numbers = {_normalize_number(n) for n in _NUMBER.findall(sentence)} - {""}
        if claim_numbers and not claim_numbers.issubset(numbers):
            overlap *= 0.35  # a wrong number can still share words; discount hard
        if overlap > best_score:
            best_score, best_span = overlap, sentence[:400]
    return best_score >= _SUPPORT_THRESHOLD, round(best_score, 3), best_span


def _ref_body(name: str, location: str, hits: list[dict]) -> str | None:
    for hit in hits:
        if (hit.get("document") or "").strip() == name.strip() and location_matches(
                location, hit.get("location") or ""):
            return hit.get("body") or ""
    return None


def _llm_verify(claims: list[dict], bodies: dict[int, str]) -> dict[int, bool] | None:
    """Optional batch model pass; returns {claim_index: supported} or None."""
    model_name = os.getenv("AGENTFLOW_CLAIM_VERIFY_MODEL")
    if not model_name or not claims:
        return None
    from agentflow.runtime import gateway
    items = [{"i": i, "claim": c["text"],
              "evidence": bodies.get(i, "")[:1200]} for i, c in enumerate(claims)]
    prompt = ("判断每条断言是否被其证据原文支持。只返回 JSON 数组，元素为 "
              '{"i": 索引, "supported": true/false}。不要输出其他内容。\n'
              + json.dumps(items, ensure_ascii=False))
    try:
        raw = gateway.model(prompt, model_name=model_name, json_mode=True)
        parsed = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
        if not isinstance(parsed, list):
            return None
        return {int(x["i"]): bool(x.get("supported"))
                for x in parsed if isinstance(x, dict) and "i" in x}
    except Exception:
        return None


def verify(text: str, hits: list[dict]) -> dict:
    """Verify every cited claim; never raises, never mutates the answer."""
    claims = split_claims(text or "")
    bodies: dict[int, str] = {}
    results: list[dict] = []
    for i, claim in enumerate(claims):
        refs = [(n, loc) for n, loc in claim["refs"] if _MARK.search(loc)]
        if not refs:
            continue
        bodies[i] = "\n".join(
            body for body in (_ref_body(n, loc, hits) for n, loc in refs) if body is not None
        )
        found = any(_ref_body(n, loc, hits) is not None for n, loc in refs)
        supported, score, span = claim_supported(claim["text"], bodies[i])
        results.append({
            "index": i, "claim": claim["text"][:400], "refs": refs,
            "reference_found": found, "supported": bool(found and supported),
            "score": score, "evidence_span": span,
        })
    llm = _llm_verify(claims, bodies)
    mode = "rules"
    if llm:
        mode = "model"
        for row in results:
            if row["index"] in llm:
                row["supported"] = bool(llm[row["index"]])
    unsupported = [r for r in results if not r["supported"]]
    return {
        "mode": mode, "checked": len(results),
        "supported": len(results) - len(unsupported),
        "unsupported": unsupported,
        "supported_ratio": round((len(results) - len(unsupported)) / len(results), 3)
        if results else 1.0,
        "claims": results,
    }
