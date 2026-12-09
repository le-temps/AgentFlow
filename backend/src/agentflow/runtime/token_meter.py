"""Token estimation for context-pressure measurement (CJK-aware heuristic).

DeepSeek Harness' token meter defaults to a four-characters-per-token heuristic
that underprices CJK and JSON documents. AgentFlow prices CJK ideographs as one
token each and Latin text at ~4 characters per token, adding a small per-message
structural overhead, so Chinese transcripts price closer to real tokenization.

This is still a heuristic, not provider-exact tokenization: the DSH dev notes
flag the same gap and defer exact tokenization to the measurement service. The
estimate is only used to decide *when* to compact and *how much* to retain, so a
moderate constant error is harmless.
"""

import json
import re

# Per-message framing: role, delimiters, and provider serialization overhead.
MESSAGE_OVERHEAD_TOKENS = 4

# CJK ideographs, kana, and full-width forms tokenize roughly one-per-character.
_CJK_RE = re.compile(
    "[\u2e80-\u2e99\u2e9b-\u2ef3\u2f00-\u2fd5\u3000-\u303f\u3040-\u30ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]"
)


def estimate_tokens(text: str) -> int:
    """Estimate the token count of a string.

    CJK characters count as one token each (logographic, ~1 token/char); all
    other characters are priced at four characters per token, matching the
    common OpenAI/DeepSeek approximation.
    """
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return cjk + (other + 3) // 4


def estimate_message_tokens(message: dict) -> int:
    """Estimate the token cost of one message dict (``body`` or ``content``)."""
    body = message.get("body") or message.get("content")
    if body is None:
        return MESSAGE_OVERHEAD_TOKENS
    if isinstance(body, str):
        return MESSAGE_OVERHEAD_TOKENS + estimate_tokens(body)
    try:
        return MESSAGE_OVERHEAD_TOKENS + estimate_tokens(json.dumps(body, ensure_ascii=False))
    except (TypeError, ValueError):
        return MESSAGE_OVERHEAD_TOKENS + estimate_tokens(str(body))


def estimate_history_tokens(messages) -> int:
    """Estimate the total token cost of a message list."""
    return sum(estimate_message_tokens(message) for message in messages)
