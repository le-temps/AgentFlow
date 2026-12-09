"""Provider-neutral LLM failure classification, ported from DSH `llm/llm/src/error.ts`.

Only the codes and classifiers AgentFlow needs: context-window overflow (which
feeds compaction's overflow recovery) and terminal quota exhaustion.
"""

import re

CONTEXT_WINDOW_EXCEEDED = "CONTEXT_WINDOW_EXCEEDED"
QUOTA = "QUOTA"
RATE_LIMIT = "RATE_LIMIT"
SERVER = "SERVER"
TIMEOUT = "TIMEOUT"
TRANSPORT = "TRANSPORT"

# Provider-neutral codes safe to retry (mirrors DSH LLM_FAILURE_CODES retryChoice,
# minus QUOTA, which AgentFlow treats as terminal).
RETRYABLE_CODES = frozenset({RATE_LIMIT, SERVER, TIMEOUT, TRANSPORT})


def classify_http_status(status: int) -> str:
    """Map a provider HTTP status to a provider-neutral code."""
    if status == 429:
        return RATE_LIMIT
    if status in (408, 504):
        return TIMEOUT
    if 500 <= status < 600:
        return SERVER
    return f"HTTP_{status}"


class LlmError(Exception):
    """A model request failure carrying a provider-neutral code (DSH HarnessError analog)."""

    def __init__(self, message: str, code: str, cause: Exception | None = None):
        super().__init__(message)
        self.code = code
        self.cause = cause


_STRUCTURED_CONTEXT_OVERFLOW = re.compile(
    r"(?:^|[^a-z0-9])context[\s_-](?:length|window)[\s_-]"
    r"(?:exceed(?:ed|s)?|overflow(?:ed)?|limit[\s_-]exceeded)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_MAX_CONTEXT = re.compile(
    r"\b(?:maximum|max)(?:\s+(?:allowed|supported))?\s+context\s+(?:length|window)\b",
    re.IGNORECASE,
)
_TOO_LARGE_FOR_CONTEXT = re.compile(
    r"\b(?:request|prompt|input|messages?)\s+(?:is\s+|are\s+)?"
    r"too\s+(?:large|long)\s+for\s+(?:(?:this|the)\s+)?"
    r"(?:model(?:'s)?\s+)?context(?:\s+window)?\b",
    re.IGNORECASE,
)
_INPUT_TOO_LONG = re.compile(
    r"\b(?:input|prompt|request)\s+(?:is\s+)?too\s+(?:long|large)\s+for\s+(?:this|the)\s+model\b",
    re.IGNORECASE,
)
_EXCEEDS_MODEL_CONTEXT = re.compile(
    r"\b(?:input|prompt|request|messages?)\b.{0,40}"
    r"\b(?:exceed(?:s|ed)?|overflows?|is\s+larger\s+than)\b.{0,40}"
    r"\b(?:the\s+)?(?:model(?:'s)?\s+)?context(?:\s+(?:length|window))?\b",
    re.IGNORECASE,
)


def is_context_window_exceeded(detail: str) -> bool:
    """True when the detail text names a request exceeding the model context window."""
    return bool(
        _STRUCTURED_CONTEXT_OVERFLOW.search(detail)
        or _MAX_CONTEXT.search(detail)
        or _TOO_LARGE_FOR_CONTEXT.search(detail)
        or _INPUT_TOO_LONG.search(detail)
        or _EXCEEDS_MODEL_CONTEXT.search(detail)
    )


def is_quota_exceeded(detail: str) -> bool:
    """True only for terminal quota/balance/credit/budget wording, not transient rate limits."""
    return bool(
        re.search(r"\binsufficient[\s_-]+(?:quota|balance|credits?)\b", detail, re.IGNORECASE)
        or re.search(r"\b(?:quota|usage[\s_-]+limit)[\s_-]+(?:exceeded|exhausted|reached)\b",
                     detail, re.IGNORECASE)
        or re.search(r"\bexceed(?:ed|s)?[\s_-]+(?:(?:your|the)[\s_-]+)?(?:current[\s_-]+)?quota\b",
                     detail, re.IGNORECASE)
        or re.search(r"\b(?:balance|credits?)[\s_-]+(?:exhausted|depleted)\b", detail, re.IGNORECASE)
        or re.search(r"\bout[\s_-]+of[\s_-]+(?:credits?|budget)\b", detail, re.IGNORECASE)
    )
