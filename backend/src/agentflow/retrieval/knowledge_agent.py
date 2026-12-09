"""Knowledge sub-agent: the document workflow (plan → research → write → review).

Encapsulates the Planner/Researcher/Writer/Reviewer chain as a delegatable
sub-agent, so the personal agent can hand off document work through
`delegate_agent("knowledge", ...)` / `start_agent("knowledge", ...)` instead of
the hardcoded knowledge route. Takes injected `model_call` and `search_call` so
it stays free of engine imports and respects per-task model/clearance.
"""

import json

from agentflow.workflow import agents


def _source_excerpts(hits):
    if not hits:
        return "未在知识库中找到相关证据。"
    return "\n\n".join(f"[{h['document']}, {h['location']}]\n{h['body']}" for h in hits)


def run(prompt: str, model_call, search_call) -> str:
    """Run the document workflow and return a source-cited report string."""
    # 1. Plan
    try:
        raw = agents.invoke(agents.AgentRequest(
            role="planner",
            input="Return ONLY a JSON array of 2-4 actionable steps for this goal. "
                  f"Include research and a final deliverable. Goal: {prompt}"),
            model_call, search_call).output
        plan = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
        if not isinstance(plan, list) or not all(isinstance(s, str) for s in plan):
            raise ValueError("Planner returned an invalid plan")
    except Exception:
        plan = [prompt]
    # 2. Research
    evidence = []
    for step in plan:
        evidence.extend(agents.invoke(agents.AgentRequest(
            role="researcher", input=step + " " + prompt), model_call, search_call).sources)
    unique = list({h["id"]: h for h in evidence}.values())
    context = "\n".join(f'[{h["document"]}, {h["location"]}] {h["body"]}' for h in unique)
    # 3. Write
    try:
        draft = agents.invoke(agents.AgentRequest(
            role="writer",
            input="Complete the goal. Cite supplied documents as [filename, location]. "
                  "Do not invent citations; state uncertainty if evidence is missing.\n"
                  f"Goal: {prompt}\nPlan: {plan}\nEvidence:\n{context}"),
            model_call, search_call).output
    except Exception:
        return _source_excerpts(unique)
    # 4. Review (with one follow-up research + revise round)
    try:
        raw = agents.invoke(agents.AgentRequest(
            role="reviewer",
            input="Review the draft against goal and evidence. Return ONLY JSON with keys "
                  '"approved" (boolean), "reason" (string), "revision" (string), '
                  '"follow_up_query" (string, empty unless more evidence is needed). '
                  "Revise unsupported claims or state uncertainty.\n"
                  f"Goal: {prompt}\nEvidence:\n{context}\nDraft:\n{draft}"),
            model_call, search_call).output
        verdict = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
        if not isinstance(verdict, dict) or not isinstance(verdict.get("approved"), bool):
            raise ValueError("Reviewer returned an invalid verdict")
    except Exception:
        return draft or _source_excerpts(unique)
    follow_up = str(verdict.get("follow_up_query") or "").strip()
    revised = False
    if follow_up:
        more = agents.invoke(agents.AgentRequest(role="researcher", input=follow_up),
                             model_call, search_call).sources
        if more:
            extra = "\n".join(f'[{h["document"]}, {h["location"]}] {h["body"]}' for h in more)
            try:
                draft = agents.invoke(agents.AgentRequest(
                    role="writer",
                    input="Revise the answer using this additional evidence. Cite sources as "
                          f"[filename, location]. Goal: {prompt}\nDraft:\n{draft}\nNew evidence:\n{extra}"),
                    model_call, search_call).output
            except Exception:
                draft = _source_excerpts(unique + more)
            unique = unique + more
            revised = True
    if revised or verdict.get("approved"):
        return draft or _source_excerpts(unique)
    revision = str(verdict.get("revision") or "").strip()
    return revision or _source_excerpts(unique)
