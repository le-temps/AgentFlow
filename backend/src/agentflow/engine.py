"""Small, explicit multi-agent workflow with durable events."""

import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

from agentflow import time_context

from agentflow import agents, context, document, external_agents, fs, goal, harness, knowledge, mcp_client, python_harness, sandbox, schedule, shell, skill_catalog, store, team, web, worker_jobs, workspace

_running = set()
_lock = threading.Lock()
_dsh_worker_wakeup = None


def _load_local_env():
    """Load only model settings from an ignored local .env file."""
    path = Path(__file__).resolve().parents[3] / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        key = key.strip()
        if separator and (key.startswith("AGENTFLOW_MODEL_") or key in {"AGENTFLOW_EXTERNAL_AGENTS", "AGENTFLOW_TIMEZONE"}) and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


_load_local_env()


def model(prompt, on_delta=None, model_name=None):
    key = os.getenv("AGENTFLOW_MODEL_API_KEY")
    if not key:
        raise RuntimeError("Set AGENTFLOW_MODEL_API_KEY to run agent tasks")
    base = os.getenv("AGENTFLOW_MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    name = model_name or os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    style = os.getenv("AGENTFLOW_MODEL_API_STYLE", "chat_completions")
    if style not in {"chat_completions", "responses"}:
        raise ValueError(f"Unsupported model API style: {style}")
    clock = time_context.reminder(time_context.sample())
    payload = ({"model": name, "instructions": clock, "input": prompt, "stream": bool(on_delta)} if style == "responses"
               else {"model": name, "messages": [{"role": "system", "content": clock},
                                                  {"role": "user", "content": prompt}],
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
    task_model = store.one("SELECT * FROM tasks WHERE id=?", (task_id,))
    model_name = (task_model or {}).get("model_name") or os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    if role == "researcher":
        model_name = "local_fts"
    emit(task_id, "agent_call", agent=role, input=input_text, model=model_name)
    try:
        response = agents.invoke(agents.AgentRequest(role=role, input=input_text),
                                 lambda prompt, **kwargs: model(prompt, model_name=model_name, **kwargs),
                                 search, on_delta)
    except Exception as exc:
        emit(task_id, "agent_error", agent=role, error=str(exc),
             duration_ms=round((time.perf_counter() - started) * 1000))
        raise
    emit(task_id, "agent_result", agent=role, output=response.output,
         sources=response.sources, duration_ms=round((time.perf_counter() - started) * 1000))
    return response


def create(goal, require_plan_approval=False, access_level="public", mode="task",
           workspace_id="agentflow", model_name=None, permission_mode="ask"):
    if mode not in {"auto", "agent", "chat", "task"}:
        raise ValueError(f"Unsupported mode: {mode}")
    if permission_mode not in {"read_only", "ask", "full"}:
        raise ValueError(f"Unsupported permission mode: {permission_mode}")
    task_id = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status,plan_approval_required,access_level,mode,workspace_id,model_name,permission_mode) "
              "VALUES(?,?,'queued',?,?,?,?,?,?)", (task_id, goal, int(require_plan_approval),
                                                  access_level, mode, workspace_id, model_name, permission_mode))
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


def _worker_finished(task_id, job_id):
    """Feed a finished background job back into its personal-agent conversation."""
    dsh_wakeup = None
    with _lock:
        task = store.one("SELECT route,cancel_requested FROM tasks WHERE id=?", (task_id,))
        if not task or task["route"] != "agent" or task["cancel_requested"]:
            return
        job = worker_jobs.get(task_id, job_id)
        if job["status"] not in {"completed", "failed"}:
            return
        body = json.dumps({"job_id": job_id, "agent": job["agent"],
                           "status": job["status"], "result": job["result"],
                           "error": job["error"]}, ensure_ascii=False)
        message_id = store.new_id()
        if store.one("SELECT id FROM dsh_sessions WHERE id=?", (task_id,)):
            store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'worker',?)",
                      (message_id, task_id, body))
            dsh_wakeup = _dsh_worker_wakeup
        elif task_id in _running:
            store.run("INSERT INTO pending_messages(id,task_id,body,mode,role) "
                      "VALUES(?,?,?,'agent','worker')", (message_id, task_id, body))
        else:
            store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'worker',?)",
                      (message_id, task_id, body))
            store.run("UPDATE tasks SET mode='agent',status='queued',result='' WHERE id=?", (task_id,))
            _running.add(task_id)
            threading.Thread(target=_work, args=(task_id,), daemon=True).start()
    emit(task_id, "worker_result_delivered", job_id=job_id, message_id=message_id)
    if dsh_wakeup is not None:
        dsh_wakeup(task_id)


def _context_messages(item):
    """Keep durable history intact while sending only unsummarized turns to prompts."""
    messages = item["messages"]
    through = max(0, min(int(item.get("conversation_summary_through") or 0), len(messages)))
    summary = item.get("conversation_summary") or ""
    prefix = [{"role": "system", "body": "Earlier conversation summary: " + summary}] if summary else []
    objective = _goal_context(item.get("id"))
    if objective:
        prefix.append({"role": "system", "body": objective})
    return prefix + messages[through:]


def _goal_context(task_id):
    current = goal.get(task_id) if task_id else None
    return "Current long-term objective: " + current["objective"] if current and current["phase"] == "active" else ""


def _work(task_id):
    try:
        store.run("UPDATE tasks SET status='running' WHERE id=?", (task_id,))
        item = store.task(task_id)
        emit(task_id, "turn_started", message_count=len(item["messages"]))
        decision = harness.decide(item.get("mode") or "task", _context_messages(item),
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
            history = "\n".join(f'{m["role"]}: {m["body"]}' for m in _context_messages(item))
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
        history = "\n".join(f'{m["role"]}: {m["body"]}' for m in _context_messages(item))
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
    def cancelled():
        row = store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))
        return bool(row and row["cancel_requested"])
    summary_through = max(0, min(int(item.get("conversation_summary_through") or 0), len(item["messages"])))
    compacted_count = 0
    def mark_compacted(count):
        nonlocal compacted_count
        compacted_count = count
    def checkpoint(step, history):
        store.save_turn_checkpoint(task_id, step, history)
        store.run("UPDATE tasks SET turn_step=? WHERE id=?", (step, task_id))
    store.clear_turn_checkpoint(task_id)
    store.run("UPDATE tasks SET turn_step=0 WHERE id=?", (task_id,))
    try:
        context_text = context.build_context(workspace.path_for(item.get("workspace_id") or "agentflow"))
        objective = _goal_context(task_id)
        if objective:
            context_text += "\n" + objective
        core_memory = python_harness.render_core_memory(store.core_memory_get(task_id))
        answer, summary = python_harness.run_turn_recovering(
            item["messages"][summary_through:], registry,
            lambda kind, **payload: emit(task_id, kind, **payload),
            gateway=python_harness.OpenAIModelGateway(item.get("model_name")),
            context=context_text,
            is_cancelled=cancelled,
            summary=item.get("conversation_summary") or "",
            core_memory=core_memory, on_compacted=mark_compacted,
            checkpoint=checkpoint)
        next_through = summary_through + compacted_count
        if summary != (item.get("conversation_summary") or "") or next_through != summary_through:
            store.run("UPDATE tasks SET conversation_summary=?,conversation_summary_through=? WHERE id=?",
                      (summary, next_through, task_id))
    except python_harness.TurnCancelled:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused", reason="cancelled")
        return
    except Exception as exc:
        emit(task_id, "agent_error", agent="personal_agent", error=str(exc))
        raise
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    emit(task_id, "agent_completed", agent="personal_agent", output=answer)
    store.run("UPDATE tasks SET status='completed',result=? WHERE id=?", (answer, task_id))
    store.clear_turn_checkpoint(task_id)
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
    task_workspace = store.one("SELECT * FROM tasks WHERE id=?", (task_id,))
    permission_mode = task_workspace.get("permission_mode", "ask") if task_workspace else "ask"
    if permission_mode == "read_only":
        registry = python_harness.ToolRegistry()
    elif permission_mode == "full":
        registry = python_harness.ToolRegistry(allowed_effects=("read", "write"))
    else:
        registry = python_harness.ToolRegistry(approve=_approval_guard(task_id))
    workers = python_harness.AgentRegistry()
    root = workspace.path_for(task_workspace["workspace_id"]) if task_workspace else workspace.ROOT
    task_model_name = task_workspace.get("model_name") if task_workspace else None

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
                                          "Report what you actually did and any uncertainty.\nTask: " + prompt,
                                          model_name=task_model_name))
    workers.register("knowledge", "Search the uploaded document library with access controls",
                     lambda prompt: json.dumps(search_documents({"query": prompt, "limit": 5}),
                                               ensure_ascii=False))
    from agentflow import digital_humans
    digital_humans.register_profiles(workers, task_model_name, context.build_context(root))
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
            "agent": {"type": "string"}, "task": {"type": "string"},
            "timeout_seconds": {"type": "integer"}},
            "required": ["agent", "task"], "additionalProperties": False},
        lambda args: {"job_id": worker_jobs.start(
            task_id, workers, args["agent"], args["task"],
            lambda kind, **payload: emit(task_id, kind, **payload),
            on_finish=lambda job_id: _worker_finished(task_id, job_id),
            timeout_seconds=args.get("timeout_seconds"))}))
    registry.register(python_harness.Tool(
        "get_agent", "Read the status and result of a previously started background worker",
        {"type": "object", "properties": {"job_id": {"type": "string"}},
         "required": ["job_id"], "additionalProperties": False},
        lambda args: worker_jobs.get(task_id, args["job_id"])))
    registry.register(python_harness.Tool(
        "cancel_agent", "Request cancellation of a queued or running background worker",
        {"type": "object", "properties": {"job_id": {"type": "string"}},
         "required": ["job_id"], "additionalProperties": False},
        lambda args: worker_jobs.cancel(task_id, args["job_id"])))
    registry.register(python_harness.Tool(
        "search_messages", "Search this conversation's complete saved history for older context",
        {"type": "object", "properties": {"query": {"type": "string"},
                                         "limit": {"type": "integer"}},
         "required": ["query"], "additionalProperties": False},
        lambda args: store.search_messages(task_id, args["query"], args.get("limit", 10))))
    registry.register(python_harness.Tool(
        "read_message_context", "Read a saved message and nearby messages by message ID",
        {"type": "object", "properties": {"message_id": {"type": "string"},
                                         "before": {"type": "integer"},
                                         "after": {"type": "integer"}},
         "required": ["message_id"], "additionalProperties": False},
        lambda args: store.read_message_context(task_id, args["message_id"],
                                                args.get("before", 3), args.get("after", 3))))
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

    def todo_write(args):
        raw = args["todos"]
        todos = []
        seen = set()
        active = 0
        for item in raw:
            content = str(item["content"]).strip()
            if not content:
                raise ValueError("todo content must be a non-empty string")
            if content in seen:
                raise ValueError(f"duplicate todo content: {content}")
            seen.add(content)
            if item["status"] == "in_progress":
                active += 1
            todos.append({"content": content, "status": item["status"]})
        if active > 1:
            raise ValueError(f"at most one todo may be in_progress (got {active})")
        store.run("UPDATE tasks SET todos=? WHERE id=?", (json.dumps(todos, ensure_ascii=False), task_id))
        counts = {"pending": 0, "inProgress": 0, "completed": 0}
        for todo in todos:
            key = {"pending": "pending", "in_progress": "inProgress", "completed": "completed"}[todo["status"]]
            counts[key] += 1
        return {"todos": todos, "counts": counts}

    registry.register(python_harness.Tool(
        "todo_write", "Record and update a task list to plan multi-step work and show progress; "
        "skip it for trivial single-step tasks. Add one todo per concrete step before you start. "
        "The COMPLETE task list replaces any previous list. Mark each todo completed as soon as it is done.",
        {"type": "object", "properties": {"todos": {"type": "array", "items": {
            "type": "object", "properties": {
                "content": {"type": "string"},
                "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}},
            "required": ["content", "status"], "additionalProperties": False}}},
         "required": ["todos"], "additionalProperties": False},
        todo_write,
        output={"type": "object", "properties": {
            "todos": {"type": "array", "items": {"type": "object", "properties": {
                "content": {"type": "string"}, "status": {"type": "string"}},
                "required": ["content", "status"], "additionalProperties": False}},
            "counts": {"type": "object", "properties": {
                "pending": {"type": "integer"}, "inProgress": {"type": "integer"},
                "completed": {"type": "integer"}},
                "required": ["pending", "inProgress", "completed"], "additionalProperties": False}},
            "required": ["todos", "counts"], "additionalProperties": False}))

    def ask_user_question(args):
        questions = args["questions"]
        question_id = store.request_user_questions(task_id, questions)
        emit(task_id, "user_questions_required", question_id=question_id, questions=questions)
        for _ in range(240):  # ~120s foreground wait
            answers = store.user_question_answers(question_id)
            if answers is not None:
                emit(task_id, "user_questions_answered", question_id=question_id, answers=answers)
                return {"answers": answers}
            time.sleep(0.5)
        emit(task_id, "user_questions_skipped", question_id=question_id)
        return {"answers": []}

    registry.register(python_harness.Tool(
        "ask_user_question", "Ask the user a concise question when you need confirmation, a choice, "
        "or missing information before proceeding.",
        {"type": "object", "properties": {"questions": {"type": "array", "items": {
            "type": "object", "additionalProperties": True, "properties": {
                "id": {"type": "string"}, "question": {"type": "string"},
                "header": {"type": "string"},
                "options": {"type": "array", "items": {"type": "object", "additionalProperties": True,
                    "properties": {"label": {"type": "string"}, "description": {"type": "string"}}}},
                "multi_select": {"type": "boolean"}},
            "required": ["id", "question"]}}},
         "required": ["questions"], "additionalProperties": False},
        ask_user_question,
        output={"type": "object", "properties": {"answers": {"type": "array", "items": {
            "type": "object", "properties": {
                "id": {"type": "string"}, "selected": {"type": "array", "items": {"type": "string"}},
                "custom": {"type": "string"}},
            "required": ["id", "selected"], "additionalProperties": False}}},
            "required": ["answers"], "additionalProperties": False}))

    registry.register(python_harness.Tool(
        "get_goal", "Read the current session goal, including the id and revision that update_goal requires.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: goal.get(task_id)))
    registry.register(python_harness.Tool(
        "create_goal", "Create a persisted goal that keeps this session working across automatic continuation "
        "rounds. Use it when the direct human request is a long-running objective; not for single-turn work.",
        {"type": "object", "properties": {
            "objective": {"type": "string"}, "max_goal_rounds": {"type": "integer"}},
         "required": ["objective"], "additionalProperties": False},
        lambda args: goal.create(task_id, args["objective"], args.get("max_goal_rounds"))))
    registry.register(python_harness.Tool(
        "update_goal", "Update the current goal.",
        {"type": "object", "properties": {
            "goal_id": {"type": "string"}, "revision": {"type": "integer"},
            "action": {"type": "string", "enum": ["edit", "pause", "resume", "complete", "blocked"]},
            "objective": {"type": "string"}, "max_goal_rounds": {"type": "integer"},
            "blocked_reason": {"type": "string"}},
         "required": ["goal_id", "revision", "action"], "additionalProperties": False},
        lambda args: goal.update(task_id, args["goal_id"], args["revision"], args["action"],
                                 args.get("objective"), args.get("max_goal_rounds"),
                                 args.get("blocked_reason"))))
    registry.register(python_harness.Tool(
        "list_feedback", "Read the human feedback recorded for this task",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: store.list_feedback(task_id)))
    registry.register(python_harness.Tool(
        "core_memory_set", "Set a core-memory block (user preferences or standing facts, always in context)",
        {"type": "object", "properties": {"block": {"type": "string"}, "content": {"type": "string"}},
         "required": ["block", "content"], "additionalProperties": False},
        lambda args: store.core_memory_set(task_id, args["block"], args["content"])))
    registry.register(python_harness.Tool(
        "core_memory_list", "List this task's core-memory blocks",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: store.core_memory_get(task_id)))
    for tool_name, description, parameters, server, remote_name in mcp_client.load_tools():
        registry.register(python_harness.Tool(
            tool_name, f"[MCP:{server['name']}] {description}".strip(), parameters,
            lambda args, _server=server, _name=remote_name: mcp_client._call_tool(_server, _name, args)))
    registry.register(python_harness.Tool(
        "web_search", "Search the web for current information and return source URLs",
        {"type": "object", "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
         "required": ["queries"], "additionalProperties": False},
        lambda args: web.search(args["queries"])))
    registry.register(python_harness.Tool(
        "web_fetch", "Fetch the content of a specific URL and return it as plain text",
        {"type": "object", "properties": {"url": {"type": "string"}},
         "required": ["url"], "additionalProperties": False},
        lambda args: web.fetch(args["url"])))
    registry.register(python_harness.Tool(
        "storage_set", "Store a JSON-serializable value under a key in the non-session storage",
        {"type": "object", "properties": {"key": {"type": "string"}, "value": {}},
         "required": ["key", "value"], "additionalProperties": False},
        lambda args: store.storage_set(args["key"], args["value"])))
    registry.register(python_harness.Tool(
        "storage_get", "Read the value stored under a key (None when absent)",
        {"type": "object", "properties": {"key": {"type": "string"}},
         "required": ["key"], "additionalProperties": False},
        lambda args: store.storage_get(args["key"])))
    registry.register(python_harness.Tool(
        "storage_list", "List the keys in the non-session storage",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: store.storage_list()))
    registry.register(python_harness.Tool(
        "read_document", "Read a txt/md/docx file from the workspace and return its text",
        {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"], "additionalProperties": False},
        lambda args: document.read_document(str(sandbox.resolve_workspace_path(args["path"], root)))))
    registry.register(python_harness.Tool(
        "write_document", "Write text content to a file (docx for .docx, plain UTF-8 otherwise)",
        {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
         "required": ["path", "content"], "additionalProperties": False},
        lambda args: document.write_document(str(sandbox.resolve_workspace_path(args["path"], root)),
                                             args["content"]), effect="write"))
    registry.register(python_harness.Tool(
        "workspace_info", "Return the workspace root path and its top-level entries",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: workspace.info(root)))
    registry.register(python_harness.Tool(
        "list_files", "List the entries of a directory in the workspace",
        {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"], "additionalProperties": False},
        lambda args: fs.list_dir(args["path"], root)))
    registry.register(python_harness.Tool(
        "glob", "Find workspace files matching a glob pattern",
        {"type": "object", "properties": {"pattern": {"type": "string"}},
         "required": ["pattern"], "additionalProperties": False},
        lambda args: fs.glob(args["pattern"], root)))
    registry.register(python_harness.Tool(
        "grep", "Search text files for a regular expression and return matching lines",
        {"type": "object", "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
         "required": ["pattern"], "additionalProperties": False},
        lambda args: fs.grep(args["pattern"], args.get("path", "."), root)))
    registry.register(python_harness.Tool(
        "run_command", "Run a shell command in the workspace (requires approval)",
        {"type": "object", "properties": {
            "command": {"type": "string"}, "description": {"type": "string"},
            "timeout_seconds": {"type": "integer"}, "workdir": {"type": "string"}},
         "required": ["command", "description"], "additionalProperties": False},
        lambda args: shell.run(args["command"], args.get("timeout_seconds"), args.get("workdir"), root),
        effect="write"))
    registry.register(python_harness.Tool(
        "deliver_file", "Record a workspace file as an explicit deliverable of this task",
        {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"], "additionalProperties": False},
        lambda args: store.add_deliverable(task_id, args["path"])))
    registry.register(python_harness.Tool(
        "list_deliverables", "List the files delivered by this task",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: store.list_deliverables(task_id)))
    registry.register(python_harness.Tool(
        "team_task_create", "Create one shared team task on the board",
        {"type": "object", "properties": {
            "subject": {"type": "string"}, "description": {"type": "string"},
            "blocked_by": {"type": "array", "items": {"type": "string"}},
            "write_scopes": {"type": "array", "items": {"type": "string"}}},
         "required": ["subject", "description"], "additionalProperties": False},
        lambda args: team.create(args["subject"], args["description"],
                                 args.get("blocked_by"), args.get("write_scopes"))))
    registry.register(python_harness.Tool(
        "team_task_list", "List shared team tasks (excludes deleted)",
        {"type": "object", "properties": {
            "status": {"type": "string"}, "owner": {"type": "string"},
            "unowned": {"type": "boolean"}, "cursor": {"type": "integer"}, "limit": {"type": "integer"}},
         "additionalProperties": False},
        lambda args: team.list_tasks(args.get("status"), args.get("owner"), args.get("unowned"),
                                     args.get("cursor", 0), args.get("limit", 50))))
    registry.register(python_harness.Tool(
        "team_task_get", "Read one shared team task by id",
        {"type": "object", "properties": {"task_id": {"type": "string"}},
         "required": ["task_id"], "additionalProperties": False},
        lambda args: team.get(args["task_id"])))
    registry.register(python_harness.Tool(
        "team_task_update", "Compare-and-set update of a shared team task",
        {"type": "object", "properties": {
            "task_id": {"type": "string"}, "expected_revision": {"type": "integer"},
            "action": {"type": "string", "enum": list(team.ACTIONS)},
            "subject": {"type": "string"}, "description": {"type": "string"},
            "blocked_by": {"type": "array", "items": {"type": "string"}},
            "write_scopes": {"type": "array", "items": {"type": "string"}},
            "owner": {"type": "string"}},
         "required": ["task_id", "expected_revision", "action"], "additionalProperties": False},
        lambda args: team.update(args["task_id"], args["expected_revision"], args["action"],
                                 args.get("subject"), args.get("description"),
                                 args.get("blocked_by"), args.get("write_scopes"), args.get("owner"))))
    registry.register(python_harness.Tool(
        "get_setting", "Read a user setting by key (None when absent)",
        {"type": "object", "properties": {"key": {"type": "string"}},
         "required": ["key"], "additionalProperties": False},
        lambda args: store.setting_get(args["key"])))
    registry.register(python_harness.Tool(
        "get_credential", "Read a named credential's value (None when absent)",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        lambda args: store.credential_get(args["name"])))
    registry.register(python_harness.Tool(
        "schedule_create", "Create a scheduled follow-up (title, prompt, RFC 5545 rrule, target)",
        {"type": "object", "properties": {
            "title": {"type": "string"}, "prompt": {"type": "string"},
            "rrule": {"type": "string"}, "target": {"type": "string"}},
         "required": ["title", "prompt", "rrule"], "additionalProperties": False},
        lambda args: schedule.create(args["title"], args["prompt"], args["rrule"],
                                     args.get("target", "this_session"))))
    registry.register(python_harness.Tool(
        "schedule_list", "List scheduled follow-ups",
        {"type": "object", "properties": {"active": {"type": "boolean"},
                                          "limit": {"type": "integer"}, "offset": {"type": "integer"}},
         "additionalProperties": False},
        lambda args: schedule.list_schedules(args.get("active"), args.get("limit", 100),
                                             args.get("offset", 0))))
    registry.register(python_harness.Tool(
        "schedule_view", "View one scheduled follow-up by id",
        {"type": "object", "properties": {"id": {"type": "string"}},
         "required": ["id"], "additionalProperties": False},
        lambda args: schedule.view(args["id"])))
    registry.register(python_harness.Tool(
        "schedule_edit", "Update/pause/resume/delete a scheduled follow-up",
        {"type": "object", "properties": {
            "id": {"type": "string"}, "action": {"type": "string",
                "enum": ["update", "pause", "resume", "delete"]},
            "title": {"type": "string"}, "prompt": {"type": "string"},
            "rrule": {"type": "string"}, "target": {"type": "string"},
            "active": {"type": "boolean"}},
         "required": ["id", "action"], "additionalProperties": False},
        lambda args: schedule.edit(args["id"], args["action"], args.get("title"), args.get("prompt"),
                                   args.get("rrule"), args.get("target"), args.get("active"))))
    return registry


def _chat_turn(task_id, item):
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    prompt = harness.conversation_prompt(_context_messages(item))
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
