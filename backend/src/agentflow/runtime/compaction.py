"""Context compaction: summarize older turns so long histories stay bounded.

Ported from DeepSeek Harness' compaction-basic package (vendor/deepseek-harness/
packages/compaction/compaction-basic), reduced to what AgentFlow's single-process
Python loop needs:

- The summarization directive is a "handoff summary for another LLM" (same
  structure as DSH's COMPACTION_INSTRUCTION).
- The landed summary is framed as an established-background checkpoint with a
  preamble plus `<compacted-summary>` tags, matching DSH's frameSummary.

Not ported, intentionally: the token meter (AgentFlow triggers on message count
instead of token pressure), the verbatim prefix replay for KV-cache reuse (the
gateway here issues one standalone call), and tool-pair-preserving range
selection (AgentFlow persists only user/assistant/worker messages, never tool
exchanges, so pairs cannot be split).
"""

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


def frame_summary(summary: str) -> str:
    """Wrap a summary in the durable checkpoint framing DSH emits as a user message."""
    return f"{CHECKPOINT_PREAMBLE}\n\n{SUMMARY_OPEN_TAG}\n{summary}\n{SUMMARY_CLOSE_TAG}"


def summarize(gateway, summary, messages):
    """Fold the prior summary plus a bounded window of older messages into one summary.

    Uses the model when available; falls back to a mechanical goal list so the
    agent still retains at least the user's stated goals and the prior summary.
    """
    lines = []
    for message in messages:
        body = (message.get("body") or "").strip()
        if not body:
            continue
        role = message.get("role")
        if role == "worker":
            lines.append(f"[后台结果] {body[:400]}")
        else:
            lines.append(f"{role}: {body[:400]}")
    transcript = "\n".join(lines)
    prompt = (
        f"{_COMPACTION_INSTRUCTION}\n\n"
        f"已有摘要：\n{summary or '(无)'}\n\n"
        f"更早的消息：\n{transcript or '(无)'}"
    )
    try:
        reply = gateway.complete([{"role": "user", "content": prompt}], [])
        text = (reply.text or "").strip()
        if text:
            return text
    except Exception:
        pass
    # Mechanical fallback: keep the prior summary plus the newest user goals.
    goals = [f"目标：{message['body'].strip()[:200]}" for message in messages
             if message.get("role") == "user" and (message.get("body") or "").strip()]
    parts = ([summary] if summary else []) + goals[-6:]
    return "\n".join(parts)[:2000] or summary


def compact(gateway, messages, summary="", keep_recent=20, max_older=40):
    """Return (new_summary, recent_messages).

    When the history exceeds `keep_recent`, summarize the older messages into a
    new running summary and keep only the recent window verbatim. The transcript
    fed to the model is bounded by `max_older` so the compaction call stays cheap.
    """
    if len(messages) <= keep_recent:
        return summary, messages
    older = messages[:-keep_recent][-max_older:]
    recent = messages[-keep_recent:]
    return summarize(gateway, summary, older), recent


def recover_from_overflow(gateway, messages, summary=""):
    """Aggressively compact after a context-window overflow.

    Mirrors DSH compaction-basic's overflow recovery: keep only the newest two
    messages verbatim and fold everything else into the running summary, so the
    immediate retry fits the model's window. No-op when there is nothing older
    to summarize (a single oversized message needs tool-result pruning instead).
    """
    return compact(gateway, messages, summary, keep_recent=2, max_older=max(1, len(messages)))
