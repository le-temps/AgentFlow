"""Model-visible request context assembly (DSH `context` package, reduced).

Combines workspace instructions and the skill-catalog summary into one context
block injected into the system prompt. The session-reference, file-reference,
and time-context pieces of DSH's context package map to AgentFlow's separate
modules (`time_context`, `search_messages`, `search_documents`).
"""

from pathlib import Path

from agentflow import agent_instructions, skill_catalog


def build_context(root: Path | None = None) -> str:
    """Assemble workspace instructions + skill-catalog summary into one block."""
    parts = []
    if root:
        parts.append(f"Current workspace directory: {root}")
    skills = skill_catalog.prompt_catalog(skill_catalog.discover())
    if skills:
        parts.append(skills)
    instructions = agent_instructions.load(root) if root else agent_instructions.load()
    if instructions:
        parts.append(instructions)
    return "\n\n".join(parts)
