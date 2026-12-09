"""Ordered prompt-section assembly, ported from DSH `core/system-prompt` (reduced).

AgentFlow keeps a single-process assembly: named, ordered sections joined
deterministically, plus lexicographic tool-schema ordering. The scope layers,
`system-prompt/assemble` waterfall, admission, and `{{variable}}` interpolation
from DSH are intentionally not ported — AgentFlow has no per-agent scopes.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class PromptSection:
    """One contributed system-prompt section, sorted by (order, name)."""
    name: str
    order: int
    text: str


def render_prompt(sections: list[PromptSection]) -> str:
    """Sort sections by (order, name), trim, drop empties, join with blank lines."""
    ordered = sorted(sections, key=lambda section: (section.order, section.name))
    parts = [section.text.strip() for section in ordered]
    return "\n\n".join(part for part in parts if part)


def order_tools(schemas: list[dict]) -> list[dict]:
    """Return tool schemas in deterministic lexicographic name order (DSH default)."""
    return sorted(schemas, key=lambda schema: schema["name"])
