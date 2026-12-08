"""Small, explicit multi-agent workflow with durable events."""

import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

from agentflow import agents, external_agents, harness, knowledge, python_harness, skill_catalog, store, worker_jobs

_running = set()
_lock = threading.Lock()


def _load_local_env():
    """Load only model settings from an ignored local .env file."""
    path = Path(__file__).resolve().parents[3] / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        key = key.strip()
        if separator and (key.startswith("AGENTFLOW_MODEL_") or key == "AGENTFLOW_EXTERNAL_AGENTS") and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


_load_local_env()


def model(prompt, on_delta=None):
    key = os.getenv("AGENTFLOW_MODEL_API_KEY")
    if not key:
        raise RuntimeError("Set AGENTFLOW_MODEL_API_KEY to run agent tasks")
    base = os.getenv("AGENTFLOW_MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    name = os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    style = os.getenv("AGENTFLOW_MODEL_API_STYLE", "chat_completions")
    if style not in {"chat_completions", "responses"}:
        raise ValueError(f"Unsupported model API style: {style}")
    payload = ({"model": name, "input": prompt, "stream": bool(on_delta)} if style == "responses"
               else {"model": name, "messages": [{"role": "user", "content": prompt}],
                     "temperature": 0.2, "stream": bool(on_delta)})
    request = urllib.request.Request(
        base + ("/responses" if style == "responses" else "/chat/completions"),
        json.dumps(payload).encode(),
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        if on_delta:
            parts = []
            for line in response:
                if not line.startswith(b"data: ") or line.strip() == b"data: [DONE]":
                    continue
                event = json.loads(line[6:])
                if style == "responses":
                    if event.get("type") in {"error", "response.failed", "response.incomplete"}:
                        raise RuntimeError(str(event.get("error") or event.get("response", {}).get("error")
                                               or "Response stream failed"))
                    delta = event.get("delta", "") if event.get("type") == "response.output_text.delta" else ""
                else:
                    delta = event["choices"][0].get("delta", {}).get("content") or ""
                if delta:
                    parts.append(delta)
                    on_delta(delta)
            return "".join(parts)
        data = json.load(response)
        if style == "responses":
            if data.get("status") not in {None, "completed"}:
                raise RuntimeError(f"Model response status: {data['status']}")
            return "".join(part.get("text", "") for item in data.get("output", [])
                           if item.get("type") == "message" for part in item.get("content", [])
                           if part.get("type") == "output_text")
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


def invoke(task_id, role, input_text, on_delta=None, search=knowledge.search):
    started = time.perf_counter()
    model_name = "local_fts" if role == "researcher" else os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    emit(task_id, "agent_call", agent=role, input=input_text, model=model_name)
    try:
        response = agents.invoke(agents.AgentRequest(role=role, input=input_text), model,
                                 search, on_delta)
    except Exception as exc:
        emit(task_id, "agent_error", agent=role, error=str(exc),
             duration_ms=round((time.perf_counter() - started) * 1000))
        raise
    emit(task_id, "agent_result", agent=role, output=response.output,
         sources=response.sources, duration_ms=round((time.perf_counter() - started) * 1000))
    return response


def create(goal, require_plan_approval=False, access_level="public", mode="task"):
    if mode not in {"auto", "agent", "chat", "task"}:
        raise ValueError(f"Unsupported mode: {mode}")
    task_id = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status,plan_approval_required,access_level,mode) "
              "VALUES(?,?,'queued',?,?,?)", (task_id, goal, int(require_plan_approval), access_level, mode))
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
        emit(task_id, "turn_started", message_count=len(item["messages"]))
        decision = harness.decide(item.get("mode") or "task", item["messages"],
                                  lambda prompt: invoke(task_id, "router", prompt).output)
        store.run("UPDATE tasks SET route=? WHERE id=?", (decision.route, task_id))
        emit(task_id, "route_selected", route=decision.route, reason=decision.reason)
        if decision.route == "agent":
            _agent_turn(task_id, item)
            return
        if decision.route == "chat":
            _chat_turn(task_id, item)
            return
        emit(task_id, "worker_dispatched", worker="knowledge", route=decision.route)
        search = lambda q: knowledge.search(q, clearance=item.get("access_level") or "public")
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
            evidence.extend(search(earlier + " " + item["goal"]))
        for i in range(item["cursor"], len(plan)):
            if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
                store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
                emit(task_id, "paused", after_step=i)
                return
            step = plan[i]
            emit(task_id, "agent_started", agent="researcher", step=i, input=step)
            hits = invoke(task_id, "researcher", step + " " + item["goal"], search=search).sources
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
            more = invoke(task_id, "researcher", follow_up, search=search).sources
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
        emit(task_id, "worker_completed", worker="knowledge")
    except Exception as exc:
        store.run("UPDATE tasks SET status='failed' WHERE id=?", (task_id,))
        emit(task_id, "failed", error=str(exc))
    finally:
        with _lock:
            _running.discard(task_id)
            queued = store.consume_pending_messages(task_id)
            if queued:
                emit(task_id, "messages_accepted", count=queued)
                _running.add(task_id)
                threading.Thread(target=_work, args=(task_id,), daemon=True).start()


def _agent_turn(task_id, item):
    """Run the Python Harness loop while retaining AgentFlow's task log."""
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    emit(task_id, "agent_started", agent="personal_agent", input=item["goal"])
    registry = _personal_tools(task_id, item.get("access_level") or "public")
    try:
        answer = python_harness.run_turn(item["messages"], registry,
                                         lambda kind, **payload: emit(task_id, kind, **payload),
                                         context=skill_catalog.prompt_catalog(skill_catalog.discover()))
    except Exception as exc:
        emit(task_id, "agent_error", agent="personal_agent", error=str(exc))
        raise
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    emit(task_id, "agent_completed", agent="personal_agent", output=answer)
    store.run("UPDATE tasks SET status='completed',result=? WHERE id=?", (answer, task_id))
    store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'assistant',?)",
              (store.new_id(), task_id, answer))
    emit(task_id, "completed", result=answer)


def _approval_guard(task_id):
    """Approve callback: request a user decision and wait for it (up to 60s)."""
    def approve(name, effect, arguments):
        approval_id = store.request_approval(task_id, name, effect,
                                             json.dumps(arguments, ensure_ascii=False))
        emit(task_id, "approval_required", approval_id=approval_id, tool=name,
             effect=effect, arguments=arguments)
        for _ in range(120):
            decision = store.one("SELECT decision FROM approvals WHERE id=?", (approval_id,))["decision"]
            if decision:
                emit(task_id, "approval_decided", approval_id=approval_id, tool=name, decision=decision)
                return decision == "approved"
            time.sleep(0.5)
        store.run("UPDATE approvals SET decision='denied' WHERE id=?", (approval_id,))
        emit(task_id, "approval_decided", approval_id=approval_id, tool=name, decision="denied")
        return False
    return approve


def _save_note(args):
    notes = Path(__file__).resolve().parents[3] / "data" / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    name = store.new_id() + ".txt"
    (notes / name).write_text(str(args["content"]), encoding="utf-8")
    return {"saved": name}


def _personal_tools(task_id, clearance):
    registry = python_harness.ToolRegistry(approve=_approval_guard(task_id))
    workers = python_harness.AgentRegistry()

    def search_documents(args):
        limit = max(1, min(args.get("limit", 5), 10))
        hits = knowledge.search(args["query"], clearance=clearance)[:limit]
        return [{"document": hit["document"], "location": hit["location"],
                 "excerpt": hit["body"][:1200]} for hit in hits]

    def list_documents(_args):
        docs = store.rows("SELECT id, folder_id, name, access_level, created_at "
                          "FROM documents ORDER BY created_at DESC")
        return [{"id": doc["id"], "name": doc["name"], "folder_id": doc["folder_id"],
                 "access_level": doc["access_level"]} for doc in docs]

    def delete_document(args):
        name = args["name"]
        docs = store.rows("SELECT id FROM documents WHERE name=?", (name,))
        if not docs:
            return {"deleted": False, "reason": f"no document named '{name}'"}
        for doc in docs:
            store.run("DELETE FROM documents WHERE id=?", (doc["id"],))
        return {"deleted": True, "name": name, "count": len(docs)}

    workers.register("general", "A focused text worker for analysis, writing and planning",
                     lambda prompt: model("You are a focused subagent. Complete only the assigned task. "
                                          "Report what you actually did and any uncertainty.\nTask: " + prompt))
    workers.register("knowledge", "Search the uploaded document library with access controls",
                     lambda prompt: json.dumps(search_documents({"query": prompt, "limit": 5}),
                                               ensure_ascii=False))
    configured = external_agents.enabled_names()
    installed = external_agents.available()
    if "codex" in configured and "codex" in installed:
        workers.register("codex", "Run installed Codex in an isolated read-only workspace",
                         lambda prompt: external_agents.run_codex(task_id, prompt, installed["codex"]))
    if "claude" in configured and "claude" in installed:
        workers.register("claude", "Run installed Claude Code with read-only tools",
                         lambda prompt: external_agents.run_claude(task_id, prompt, installed["claude"]))

    def delegate(args):
        emit(task_id, "worker_dispatched", worker=args["agent"], input=args["task"])
        output = workers.invoke(args["agent"], args["task"])
        emit(task_id, "worker_completed", worker=args["agent"], output=output)
        return {"agent": args["agent"], "output": output}

    registry.register(python_harness.Tool(
        "list_agents", "List registered worker agents available for delegation",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: workers.catalog()))
    registry.register(python_harness.Tool(
        "list_skills", "List the workspace skills available to the personal agent",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: [{"name": skill.name, "description": skill.description}
                       for skill in skill_catalog.discover()]))
    registry.register(python_harness.Tool(
        "read_skill", "Load the full instructions for a named workspace skill",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        lambda args: skill_catalog.read(args["name"])))
    registry.register(python_harness.Tool(
        "delegate_agent", "Delegate one focused task to a registered worker and receive its result",
        {"type": "object", "properties": {
            "agent": {"type": "string", "description": "Registered agent name"},
            "task": {"type": "string", "description": "Focused task instructions"}},
            "required": ["agent", "task"], "additionalProperties": False}, delegate))
    registry.register(python_harness.Tool(
        "start_agent", "Start a registered worker in the background and return its job ID immediately",
        {"type": "object", "properties": {
            "agent": {"type": "string"}, "task": {"type": "string"}},
            "required": ["agent", "task"], "additionalProperties": False},
        lambda args: {"job_id": worker_jobs.start(
            task_id, workers, args["agent"], args["task"],
            lambda kind, **payload: emit(task_id, kind, **payload))}))
    registry.register(python_harness.Tool(
        "get_agent", "Read the status and result of a previously started background worker",
        {"type": "object", "properties": {"job_id": {"type": "string"}},
         "required": ["job_id"], "additionalProperties": False},
        lambda args: worker_jobs.get(task_id, args["job_id"])))
    registry.register(python_harness.Tool(
        "search_documents", "Search uploaded documents and return source locations",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"], "additionalProperties": False}, search_documents))
    registry.register(python_harness.Tool(
        "list_documents", "List the documents uploaded to the knowledge base",
        {"type": "object", "properties": {}, "additionalProperties": False}, list_documents))
    registry.register(python_harness.Tool(
        "delete_document", "Delete a document from the knowledge base by name (requires approval)",
        {"type": "object", "properties": {"name": {"type": "string"}},
            "required": ["name"], "additionalProperties": False}, delete_document, effect="write"))
    registry.register(python_harness.Tool(
        "save_note", "Save a short text note to the local workspace (requires user approval)",
        {"type": "object", "properties": {"content": {"type": "string"}},
            "required": ["content"], "additionalProperties": False},
        _save_note, effect="write"))
    return registry


def _chat_turn(task_id, item):
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    prompt = harness.conversation_prompt(item["messages"])
    emit(task_id, "agent_started", agent="assistant", input=item["goal"])
    try:
        result = invoke(task_id, "assistant", prompt,
                        on_delta=lambda text: emit(task_id, "draft_delta", text=text)).output.strip()
        if not result:
            raise ValueError("Model returned an empty reply")
    except Exception as exc:
        emit(task_id, "degraded", agent="assistant", reason=str(exc), route="error_message")
        result = "暂时无法连接对话模型。请检查模型配置后重试。"
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    store.run("UPDATE tasks SET status='completed',result=? WHERE id=?", (result, task_id))
    store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'assistant',?)",
              (store.new_id(), task_id, result))
    emit(task_id, "completed", result=result)


def resume(task_id):
    store.run("UPDATE tasks SET cancel_requested=0,status='queued' WHERE id=?", (task_id,))
    emit(task_id, "resumed")
    launch(task_id)


def receive_message(task_id, body, mode="auto"):
    """Accept a follow-up immediately; batch messages arriving during a turn."""
    if not body or not body.strip():
        raise ValueError("Message must not be empty")
    if mode not in {"auto", "agent", "chat", "task"}:
        raise ValueError("Unknown mode")
    with _lock:
        if not store.one("SELECT id FROM tasks WHERE id=?", (task_id,)):
            raise ValueError("Task not found")
        if task_id in _running:
            message_id = store.new_id()
            store.run("INSERT INTO pending_messages(id,task_id,body,mode) VALUES(?,?,?,?)",
                      (message_id, task_id, body, mode))
            emit(task_id, "message_queued", message_id=message_id, body=body)
            return {"ok": True, "queued": True, "message_id": message_id}
        store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
                  (store.new_id(), task_id, body))
        store.run("UPDATE tasks SET goal=?,plan='[]',cursor=0,result='',plan_approved=0,"
                  "cancel_requested=0,mode=?,route='',status='queued' WHERE id=?",
                  (body, mode, task_id))
        _running.add(task_id)
        threading.Thread(target=_work, args=(task_id,), daemon=True).start()
    return {"ok": True, "queued": False}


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
