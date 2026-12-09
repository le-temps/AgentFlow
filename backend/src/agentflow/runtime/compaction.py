"""Context compaction: token-pressure-triggered summarization of older turns.

Full port of DeepSeek Harness' compaction-basic contract, reduced to what
AgentFlow's single-process Python loop needs:

- A CJK-aware token meter prices the durable history and drives both the trigger
  and the retention window; message-count thresholds are gone.
- The trigger is ``floor(min(W * threshold_ratio, W - output - headroom))`` and
  retention keeps the newest ``retain_ratio`` of the effective budget verbatim.
- The oldest span is folded into the running summary *losslessly* in bounded
  chunks, so no older message is silently dropped (this replaces the upstream
  ``max_older`` truncation that could skip middle messages).
- Oversized message bodies are pruned to a bounded transcript before the
  summarizer reads them (the tool-result-pruner analog).
- Summary output is capped via the gateway's ``max_tokens``, with a mechanical
  fallback when the model is unavailable.
- Overflow recovery keeps the newest two messages verbatim and folds the rest,
  then the caller retries once.

Not ported, intentionally: KV-cache warm-prefix replay (the gateway issues one
standalone call), and tool-pair-preserving range selection (AgentFlow persists
only user/assistant/worker messages, never tool exchanges, so pairs cannot be
split).
"""

import os
from dataclasses import dataclass

from agentflow.runtime import token_meter

CHECKPOINT_PREAMBLE = (
    "这是一段自动生成的检查点，浓缩了更早的对话以释放上下文。"
    "请把它当作已确立的背景，在其后的消息上直接继续，不要复述其中的内容，"
    "也不要提及这段检查点本身。"
)
SUMMARY_OPEN_TAG = "<compacted-summary>"
SUMMARY_CLOSE_TAG = "</compacted-summary>"

_COMPACTION_INSTRUCTION = (
    "你正在执行上下文检查点压缩。为另一个将要接续任务的 LLM 生成一份交接摘要。\n\n"
    "包含：\n"
    "- 当前进度与已做出的关键决定\n"
    "- 重要的上下文、约束或用户偏好\n"
    "- 接下来要做的事（清晰的下一步）\n"
    "- 继续任务所需的关键数据、示例或引用\n\n"
    "简洁、结构化，专注于帮助下一个 LLM 无缝接续工作。\n\n"
    "- 只输出检查点正文，不要调用任何工具。\n"
    f"- 如果对话里已有更早的 {SUMMARY_OPEN_TAG} 块，保留其中仍然成立的事实，"
    "并把更新的信息合并进这份摘要，而不是照抄。"
)


@dataclass(frozen=True)
class CompactionConfig:
    """Pressure policy for one model route.

    ``context_window`` is the model's declared window (W). ``output_reservation``
    is the caller-set output cap (O). ``headroom_tokens`` is the extra pressure
    headroom (B). The trigger is ``floor(min(W * threshold_ratio, W - O - B))``.
    """

    context_window: int = 128_000
    output_reservation: int = 4_096
    threshold_ratio: float = 0.8
    headroom_tokens: int = 8_192
    retain_ratio: float = 0.16
    retain_tokens: int | None = None  # mutually exclusive with retain_ratio
    max_tokens: int = 4_096  # summary output cap
    max_overflow_retries: int = 1
    max_chunk_tokens: int = 8_000  # per-summary-call transcript bound
    prune_chars: int = 2_000  # per-message body prune in the summarizer transcript

    @classmethod
    def from_env(cls, **overrides):
        env = {
            "context_window": _env_int("AGENTFLOW_MODEL_CONTEXT_WINDOW"),
            "output_reservation": _env_int("AGENTFLOW_COMPACT_OUTPUT_RESERVATION"),
            "threshold_ratio": _env_float("AGENTFLOW_COMPACT_THRESHOLD_RATIO"),
            "headroom_tokens": _env_int("AGENTFLOW_COMPACT_HEADROOM_TOKENS"),
            "retain_ratio": _env_float("AGENTFLOW_COMPACT_RETAIN_RATIO"),
            "max_tokens": _env_int("AGENTFLOW_COMPACT_MAX_TOKENS"),
            "prune_chars": _env_int("AGENTFLOW_COMPACT_PRUNE_CHARS"),
        }
        values = {key: value for key, value in env.items() if value is not None}
        values.update(overrides)
        return cls(**values)


def _env_int(name):
    raw = os.getenv(name)
    return int(raw) if raw else None


def _env_float(name):
    raw = os.getenv(name)
    return float(raw) if raw else None


@dataclass(frozen=True)
class Budget:
    """Resolved pressure numbers for one policy."""

    threshold_tokens: int
    retain_tokens: int
    max_tokens: int
    max_chunk_tokens: int
    prune_chars: int


def resolve(config: CompactionConfig) -> Budget:
    """Resolve a config into concrete token budgets, validating the policy."""
    effective = config.context_window - config.output_reservation - config.headroom_tokens
    if effective <= 0:
        raise ValueError(
            "Compaction budget must be positive: lower output_reservation/headroom "
            "or raise context_window"
        )
    threshold = min(int(config.context_window * config.threshold_ratio), effective)
    retain = config.retain_tokens if config.retain_tokens is not None else int(effective * config.retain_ratio)
    retain = max(1, retain)
    if retain >= threshold:
        raise ValueError("Retention budget must be smaller than the compaction threshold")
    return Budget(
        threshold_tokens=threshold,
        retain_tokens=retain,
        max_tokens=config.max_tokens,
        max_chunk_tokens=min(config.max_chunk_tokens, threshold),
        prune_chars=config.prune_chars,
    )


def should_compact(messages, config: CompactionConfig | None = None) -> bool:
    """True when the history exceeds the pressure threshold."""
    budget = resolve(config or CompactionConfig())
    return token_meter.estimate_history_tokens(messages) > budget.threshold_tokens


def frame_summary(summary: str) -> str:
    """Wrap a summary in the durable checkpoint framing DSH emits as a user message."""
    return f"{CHECKPOINT_PREAMBLE}\n\n{SUMMARY_OPEN_TAG}\n{summary}\n{SUMMARY_CLOSE_TAG}"


def prune_body(body: str, max_chars: int) -> str:
    """Trim one oversized body to a bounded transcript for the summarizer."""
    if len(body) <= max_chars:
        return body
    return body[:max_chars] + f" …[截断 {len(body) - max_chars} 字符]"


def _complete(gateway, messages, max_tokens: int):
    """Call the gateway with an output cap, tolerating gateways without the kwarg."""
    try:
        return gateway.complete(messages, [], max_tokens=max_tokens)
    except TypeError:
        return gateway.complete(messages, [])


def summarize(gateway, summary: str, messages, config: CompactionConfig) -> str:
    """Fold the prior summary plus a bounded window of older messages into one summary.

    Uses the model when available; falls back to a mechanical goal list so the
    agent still retains at least the user's stated goals and the prior summary.
    """
    budget = resolve(config)
    lines = []
    for message in messages:
        body = (message.get("body") or "").strip()
        if not body:
            continue
        role = message.get("role")
        pruned = prune_body(body, budget.prune_chars)
        if role == "worker":
            lines.append(f"[后台结果] {pruned}")
        else:
            lines.append(f"{role}: {pruned}")
    transcript = "\n".join(lines)
    prompt = (
        f"{_COMPACTION_INSTRUCTION}\n\n"
        f"已有摘要：\n{summary or '(无)'}\n\n"
        f"更早的消息：\n{transcript or '(无)'}"
    )
    try:
        reply = _complete(gateway, [{"role": "user", "content": prompt}], budget.max_tokens)
        text = (reply.text or "").strip()
        if text:
            return text
    except Exception:
        pass
    # Mechanical fallback: keep the prior summary plus the newest user goals.
    goals = [f"目标：{message['body'].strip()[:200]}" for message in messages
             if message.get("role") == "user" and (message.get("body") or "").strip()]
    parts = ([summary] if summary else []) + goals[-6:]
    return "\n".join(parts)[: budget.max_tokens] or summary


def fold_older(gateway, summary: str, older, config: CompactionConfig) -> str:
    """Fold every older message into the running summary in bounded chunks.

    Lossless by construction: each message belongs to exactly one chunk, so no
    message is skipped regardless of how long the history is.
    """
    budget = resolve(config)
    running = summary
    chunk = []
    chunk_tokens = 0
    for message in older:
        cost = token_meter.estimate_message_tokens(message)
        if chunk and chunk_tokens + cost > budget.max_chunk_tokens:
            running = summarize(gateway, running, chunk, config)
            chunk = []
            chunk_tokens = 0
        chunk.append(message)
        chunk_tokens += cost
    if chunk:
        running = summarize(gateway, running, chunk, config)
    return running


def retained_window(messages, config: CompactionConfig):
    """Return the newest message suffix that fits the retention budget."""
    budget = resolve(config)
    retained = []
    used = 0
    for message in reversed(messages):
        cost = token_meter.estimate_message_tokens(message)
        if retained and used + cost > budget.retain_tokens:
            break
        retained.append(message)
        used += cost
    retained.reverse()
    if not retained and messages:
        # Never drop the newest message, even when it alone exceeds the budget.
        retained = messages[-1:]
    return retained


def compact(gateway, messages, summary: str = "", config: CompactionConfig | None = None):
    """Return ``(new_summary, recent_messages)``.

    When the history exceeds the token threshold, fold every older message into
    the running summary (in bounded chunks) and keep only the token-budgeted
    recent suffix verbatim. A no-op returns ``(summary, messages)`` unchanged.
    """
    config = config or CompactionConfig()
    retained = retained_window(messages, config)
    older = messages[: len(messages) - len(retained)]
    if not older:
        return summary, list(messages)
    return fold_older(gateway, summary, older, config), retained


def recover_from_overflow(gateway, messages, summary: str = "", config: CompactionConfig | None = None):
    """Aggressively compact after a context-window overflow.

    Mirrors DSH compaction-basic's overflow recovery: keep only the newest two
    messages verbatim and fold everything else into the running summary, so the
    immediate retry fits the model's window. No-op when there is nothing older
    to summarize (a single oversized message needs body pruning instead).
    """
    config = config or CompactionConfig()
    if len(messages) <= 2:
        return summary, list(messages)
    older = messages[:-2]
    recent = messages[-2:]
    return fold_older(gateway, summary, older, config), recent
