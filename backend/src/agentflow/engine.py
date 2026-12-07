"""Small, explicit multi-agent workflow with durable events."""

import json
import os
import re
import threading
import time
import urllib.request

from agentflow import agents, knowledge, store

_running = set()
_lock = threading.Lock()


def model(prompt, on_delta=None):
    key = os.getenv("AGENTFLOW_MODEL_API_KEY")
    if not key:
        raise RuntimeError("Set AGENTFLOW_MODEL_API_KEY to run agent tasks")
    base = os.getenv("AGENTFLOW_MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    name = os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    request = urllib.request.Request(
        base + "/chat/completions",
        json.dumps({"model": name, "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.2, "stream": bool(on_delta)}).encode(),
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        if on_delta:
            parts = []
            for line in response:
                if not line.startswith(b"data: ") or line.strip() == b"data: [DONE]":
                    continue
                delta = json.loads(line[6:])["choices"][0].get("delta", {}).get("content") or ""
                if delta:
                    parts.append(delta)
                    on_delta(delta)
            return "".join(parts)
        data = json.load(response)
        return data["choices"][0]["message"]["content"]


def emit(task_id, kind, **payload):
    store.event(task_id, kind, payload)


def source_excerpts(hits):
    if not hits:
        return "知识库中没有足够证据完成该任务。"
    return "以下仅列出检索到的原文证据，尚未形成可靠结论：\n" + "\n".join(
        f'[{h["document"]}, {h["location"]}] {h["body"][:240]}' for h in hits[:5])


def citation_refs(text):
    return {(name.strip(), location.strip()) for name, location in
            re.findall(r"\[([^,\]\n]+),\s*([^\]\n]+)\]", text)}


def invoke(task_id, role, input_text, on_delta=None):
    started = time.perf_counter()
    model_name = "local_fts" if role == "researcher" else os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    emit(task_id, "agent_call", agent=role, input=input_text, model=model_name)
    try:
        response = agents.invoke(agents.AgentRequest(role=role, input=input_text), model,
                                 knowledge.search, on_delta)
    except Exception as exc:
        emit(task_id, "agent_error", agent=role, error=str(exc),
             duration_ms=round((time.perf_counter() - started) * 1000))
        raise
    emit(task_id, "agent_result", agent=role, output=response.output,
         sources=response.sources, duration_ms=round((time.perf_counter() - started) * 1000))
    return response


def create(goal, require_plan_approval=False):
    task_id = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status,plan_approval_required) "
              "VALUES(?,?,'queued',?)", (task_id, goal, int(require_plan_approval)))
    store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
              (store.new_id(), task_id, goal))
    emit(task_id, "task_created", goal=goal)
    launch(task_id)
    return task_id


def launch(task_id):
    with _lock:
        if task_id in _running:
            return
        _running.add(task_id)
    threading.Thread(target=_work, args=(task_id,), daemon=True).start()


def _work(task_id):
    try:
        store.run("UPDATE tasks SET status='running' WHERE id=?", (task_id,))
        item = store.task(task_id)
        plan = item["plan"]
        if not plan:
            history = "\n".join(f'{m["role"]}: {m["body"]}' for m in item["messages"])
            try:
                raw = invoke(task_id, "planner", "Return ONLY a JSON array of 2-4 actionable steps for this goal. "
                             f"Include research and a final deliverable. Conversation:\n{history}").output
                plan = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
                if not isinstance(plan, list) or not all(isinstance(x, str) for x in plan):
                    raise ValueError("Planner returned an invalid plan")
            except Exception as exc:
                plan = [item["goal"], "核对知识库证据并说明缺失信息"]
                emit(task_id, "degraded", agent="planner", reason=str(exc), route="local_search")
            store.run("UPDATE tasks SET plan=? WHERE id=?", (json.dumps(plan, ensure_ascii=False), task_id))
            emit(task_id, "plan", steps=plan, agent="planner")
        if item["plan_approval_required"] and not item["plan_approved"]:
            store.run("UPDATE tasks SET status='waiting_approval' WHERE id=?", (task_id,))
            emit(task_id, "approval_required", plan=plan)
            return
        evidence = []
        # Rebuild evidence when a process resumes after a checkpointed step.
        for earlier in plan[:item["cursor"]]:
            evidence.extend(knowledge.search(earlier + " " + item["goal"]))
        for i in range(item["cursor"], len(plan)):
            if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
                store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
                emit(task_id, "paused", after_step=i)
                return
            step = plan[i]
            emit(task_id, "agent_started", agent="researcher", step=i, input=step)
            hits = invoke(task_id, "researcher", step + " " + item["goal"]).sources
            evidence.extend(hits)
            emit(task_id, "agent_completed", agent="researcher", step=i,
                 sources=[{"document_id": h["document_id"], "document": h["document"],
                           "location": h["location"], "score": h["rank"], "excerpt": h["body"][:400]}
                          for h in hits])
            store.run("UPDATE tasks SET cursor=? WHERE id=?", (i + 1, task_id))
            emit(task_id, "step_completed", index=i, step=step)
        unique = list({h["id"]: h for h in evidence}.values())
        context = "\n".join(f'[{h["document"]}, {h["location"]}] {h["body"]}' for h in unique)
        if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
            store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
            emit(task_id, "paused", after_step=len(plan))
            return
        history = "\n".join(f'{m["role"]}: {m["body"]}' for m in item["messages"])
        emit(task_id, "agent_started", agent="writer", input=item["goal"])
        try:
            draft = invoke(task_id, "writer", "Complete the goal. Cite supplied documents as [filename, location]. "
                           "Do not invent citations; state uncertainty if evidence is missing.\n"
                           f'Conversation:\n{history}\nGoal: {item["goal"]}\nPlan: {plan}\nEvidence:\n{context}',
                           on_delta=lambda text: emit(task_id, "draft_delta", text=text)).output
        except Exception as exc:
            emit(task_id, "degraded", agent="writer", reason=str(exc), route="source_excerpts")
            draft = "模型不可用。" + source_excerpts(unique)
        emit(task_id, "agent_completed", agent="writer", output=draft)
        emit(task_id, "agent_started", agent="reviewer", input=draft)
        try:
            raw = invoke(task_id, "reviewer", "Review the draft against goal and evidence. Return ONLY JSON with keys "
                         '"approved" (boolean), "reason" (string), "revision" (string), '
                         '"follow_up_query" (string, empty unless more evidence is needed). '
                         "Revise unsupported claims or state uncertainty.\n"
                         f'Goal: {item["goal"]}\nEvidence:\n{context}\nDraft:\n{draft}').output
            verdict = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
            if not isinstance(verdict, dict) or not isinstance(verdict.get("approved"), bool):
                raise ValueError("Reviewer returned an invalid verdict")
        except Exception as exc:
            emit(task_id, "degraded", agent="reviewer", reason=str(exc), route="source_only")
            draft = source_excerpts(unique)
            verdict = {"approved": True, "reason": "模型评审不可用；只交付原文证据", "revision": "",
                       "follow_up_query": ""}
        emit(task_id, "agent_completed", agent="reviewer", **verdict)
        follow_up = str(verdict.get("follow_up_query") or "").strip()
        revised = False
        more = []
        if follow_up:
            plan.append(f"补查：{follow_up}")
            store.run("UPDATE tasks SET plan=?,cursor=? WHERE id=?",
                      (json.dumps(plan, ensure_ascii=False), len(plan) - 1, task_id))
            emit(task_id, "replanned", reason=verdict.get("reason", ""), steps=plan)
            emit(task_id, "agent_started", agent="researcher", step=len(plan) - 1, input=follow_up)
            more = invoke(task_id, "researcher", follow_up).sources
            emit(task_id, "agent_completed", agent="researcher", step=len(plan) - 1,
                 sources=[{"document_id": h["document_id"], "document": h["document"],
                           "location": h["location"], "score": h["rank"], "excerpt": h["body"][:400]}
                          for h in more])
            store.run("UPDATE tasks SET cursor=? WHERE id=?", (len(plan), task_id))
            if more:
                extra = "\n".join(f'[{h["document"]}, {h["location"]}] {h["body"]}' for h in more)
                try:
                    draft = invoke(task_id, "writer", "Revise the answer using this additional evidence. Cite sources as "
                                   f"[filename, location]. Goal: {item['goal']}\nDraft:\n{draft}\nNew evidence:\n{extra}").output
                    emit(task_id, "agent_completed", agent="writer", output=draft, revision=True)
                    emit(task_id, "agent_started", agent="reviewer", input=draft, revision=True)
                    checked = invoke(task_id, "reviewer", "Review this revised draft against the goal and all evidence. "
                                     'Return ONLY JSON with keys "approved" (boolean), "reason" (string), '
                                     '"revision" (string), "follow_up_query" (empty string). '
                                     "Reject unsupported claims.\n"
                                     f'Goal: {item["goal"]}\nEvidence:\n{context}\n{extra}\nDraft:\n{draft}').output
                    final_verdict = json.loads(checked.strip().removeprefix("```json").removesuffix("```").strip())
                    if not isinstance(final_verdict, dict) or not isinstance(final_verdict.get("approved"), bool):
                        raise ValueError("Reviewer returned an invalid revised verdict")
                    emit(task_id, "agent_completed", agent="reviewer", recheck=True, **final_verdict)
                    revised = final_verdict["approved"]
                    if not revised:
                        draft = source_excerpts(unique + more)
                        revised = True
                except Exception as exc:
                    emit(task_id, "degraded", agent="revision", reason=str(exc), route="source_excerpts")
                    draft = source_excerpts(unique + more)
                    revised = True
        result = (draft if revised or (verdict["approved"] and not more) else
                  str(verdict.get("revision") or "").strip() or source_excerpts(unique))
        valid_refs = {(h["document"], h["location"]) for h in unique + more}
        cited_refs = citation_refs(result)
        if (cited_refs - valid_refs) or (valid_refs and not cited_refs):
            emit(task_id, "citation_rejected", invalid=sorted(cited_refs - valid_refs),
                 missing=bool(valid_refs and not cited_refs))
            result = source_excerpts(unique + more)
        if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
            store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
            emit(task_id, "paused", after_step=len(plan))
            return
        for offset in range(0, len(result), 100):
            emit(task_id, "output_delta", text=result[offset:offset + 100])
        store.run("UPDATE tasks SET status='completed',result=? WHERE id=?", (result, task_id))
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'assistant',?)",
                  (store.new_id(), task_id, result))
        emit(task_id, "completed", result=result)
    except Exception as exc:
        store.run("UPDATE tasks SET status='failed' WHERE id=?", (task_id,))
        emit(task_id, "failed", error=str(exc))
    finally:
        with _lock:
            _running.discard(task_id)


def resume(task_id):
    store.run("UPDATE tasks SET cancel_requested=0,status='queued' WHERE id=?", (task_id,))
    emit(task_id, "resumed")
    launch(task_id)


def approve_plan(task_id, plan=None):
    item = store.task(task_id)
    if not item or item["status"] != "waiting_approval":
        raise ValueError("Task is not waiting for plan approval")
    approved = plan if plan is not None else item["plan"]
    if not isinstance(approved, list) or not approved or not all(
            isinstance(x, str) and x.strip() for x in approved):
        raise ValueError("Approved plan must contain nonempty steps")
    store.run("UPDATE tasks SET plan=?,cursor=0,plan_approved=1 WHERE id=?",
              (json.dumps(approved, ensure_ascii=False), task_id))
    emit(task_id, "plan_approved", steps=approved)
    resume(task_id)


def reroute(task_id, plan, reason):
    item = store.task(task_id)
    if not item or item["status"] not in {"paused", "failed", "waiting_approval"}:
        raise ValueError("Pause or wait for the task before changing its plan")
    if not isinstance(plan, list) or not plan or not all(isinstance(x, str) and x.strip() for x in plan):
        raise ValueError("Plan must contain nonempty steps")
    store.run("UPDATE tasks SET plan=?,cursor=0,plan_approved=0,cancel_requested=0,"
              "status='waiting_approval' WHERE id=?", (json.dumps(plan, ensure_ascii=False), task_id))
    emit(task_id, "rerouted", reason=reason, steps=plan)
