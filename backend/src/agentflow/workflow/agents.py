"""Small common call contract for internal agents and compatible tools."""

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class AgentRequest:
    role: str
    input: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentResponse:
    role: str
    output: str = ""
    sources: list[dict[str, Any]] = field(default_factory=list)


ROLES = frozenset({"router", "assistant", "planner", "researcher", "writer", "reviewer"})


def invoke(request: AgentRequest, model_call: Callable, search_call: Callable,
           on_delta: Callable | None = None) -> AgentResponse:
    if request.role not in ROLES:
        raise ValueError(f"Unknown agent role: {request.role}")
    if not request.input.strip():
        raise ValueError("Agent input cannot be empty")
    if request.role == "researcher":
        hits = search_call(request.input)
        return AgentResponse(role=request.role, sources=hits)
    kwargs = {"on_delta": on_delta} if on_delta is not None else {}
    output = model_call(request.input, **kwargs)
    if not isinstance(output, str):
        raise ValueError(f"{request.role} must return text")
    return AgentResponse(role=request.role, output=output)
