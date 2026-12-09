"""Agentic search: query rewrite + evidence sufficiency + gap-driven iteration.

The Deep Path of the retrieval layer, mirroring the JD 知医 Agentic Search
controller: rewrite the query into retrieval variants, judge whether the merged
evidence actually covers the question, and re-search only for explicit gaps
(bounded rounds). Every model call degrades gracefully — without an API key the
deep search collapses to the ordinary hybrid search.
"""

from __future__ import annotations

import json
import os

from agentflow.retrieval import knowledge


def model_available() -> bool:
    return bool(os.getenv("AGENTFLOW_MODEL_API_KEY"))


def _parse_json(raw) -> object:
    text = (raw or "").strip().removeprefix("```json").removesuffix("```").strip()
    return json.loads(text)


def rewrite_query(query: str) -> list[str]:
    """Expand a query into 2-4 retrieval variants (synonyms, zh/en, broader/narrower)."""
    from agentflow.runtime import gateway
    prompt = (
        "你是检索改写器。把下面的查询改写为 2-4 个更适合检索的变体，"
        "覆盖同义词、中英文表达、更具体或更宽泛的说法。"
        "只返回 JSON 字符串数组，不要输出其他内容。\n查询：" + query
    )
    try:
        variants = _parse_json(gateway.model(prompt))
    except Exception:
        return [query]
    if not isinstance(variants, list):
        return [query]
    cleaned = [str(v).strip() for v in variants if str(v).strip()]
    return cleaned[:4] or [query]


def assess_sufficiency(query: str, evidence: list[dict]) -> dict:
    """Judge whether the merged evidence covers the query; return missing directions."""
    from agentflow.runtime import gateway
    excerpts = "\n".join(f"- {h.get('document')} {h.get('location')}: {h.get('body', '')[:200]}"
                         for h in evidence[:8])
    prompt = (
        "判断以下检索证据是否足以回答查询。"
        '只返回 JSON：{"sufficient": true/false, "gaps": ["缺少的检索方向1", ...]}，不要其他内容。\n'
        f"查询：{query}\n证据：\n{excerpts}"
    )
    try:
        verdict = _parse_json(gateway.model(prompt))
    except Exception:
        return {"sufficient": True, "gaps": []}
    if not isinstance(verdict, dict):
        return {"sufficient": True, "gaps": []}
    return {"sufficient": bool(verdict.get("sufficient", True)),
            "gaps": [str(g).strip() for g in (verdict.get("gaps") or []) if str(g).strip()]}


def search_deep(query: str, limit: int = 5, clearance: str = "public", max_rounds: int = 2):
    """Rewrite → retrieve → judge → gap-retrieve (bounded) → merged evidence.

    Dedupes by chunk id and returns the top `limit` hits by relevance score.
    """
    if not model_available():
        return knowledge.search(query, limit, clearance)
    queries = [query]
    try:
        queries = rewrite_query(query) or [query]
    except Exception:
        queries = [query]
    evidence: dict[str, dict] = {}
    for q in queries[:4]:
        for hit in knowledge.search(q, limit, clearance):
            evidence[hit["id"]] = hit
    if max_rounds > 1:
        try:
            verdict = assess_sufficiency(query, list(evidence.values()))
            if not verdict["sufficient"] and verdict["gaps"]:
                for gap in verdict["gaps"][:2]:
                    for hit in knowledge.search(gap, limit, clearance):
                        evidence[hit["id"]] = hit
        except Exception:
            pass
    return sorted(evidence.values(), key=lambda h: -(h.get("rank") or 0.0))[:limit]
