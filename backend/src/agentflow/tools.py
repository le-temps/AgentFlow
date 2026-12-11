"""Tool registry for the personal agent.

Builds the per-task ``ToolRegistry`` and ``AgentRegistry`` from the domain and
adapter modules. Engine-internal collaborators (the event emitter and the
background-worker-finish callback) are injected, so this module never imports
the orchestration module (no engine<->tools cycle).
"""

import json
import time
from pathlib import Path

from agentflow.adapters import mcp_client, web

from agentflow.collaboration import team

from agentflow.delegation import agents, external_agents, work_orders, worker_jobs

from agentflow.infra import context, fs, sandbox, shell, skill_catalog, workspace

from agentflow.memory import agent_memory, goal

from agentflow.persistence import store

from agentflow.retrieval import agentic, document, knowledge, knowledge_agent, viking

from agentflow.runtime import code_runner, python_harness

from agentflow.scheduling import schedule


def _approval_guard(task_id, pre_approved=None, emit=None):
    """Approve callback (deferred): request a decision and pause the turn.

    `pre_approved` maps canonical `(tool, arguments)` to a decision ('approved' or
    'denied'), used on resume to replay a decision the user already made without
    re-asking.
    """
    def approve(name, effect, arguments):
        if pre_approved and name in pre_approved:
            decision = pre_approved[name]
            emit(task_id, "approval_decided", tool=name, decision=decision)
            return decision == "approved"
        approval_id = store.request_approval(task_id, name, effect,
                                             json.dumps(arguments, ensure_ascii=False))
        emit(task_id, "approval_required", approval_id=approval_id, tool=name,
             effect=effect, arguments=arguments)
        raise python_harness.ApprovalPending(approval_id, name, effect, arguments)
    return approve


def _save_note(args):
    notes = Path(__file__).resolve().parents[3] / "data" / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    name = store.new_id() + ".txt"
    (notes / name).write_text(str(args["content"]), encoding="utf-8")
    return {"saved": name}


def personal_tools(task_id, clearance, pre_approved=None, emit=None, model=None, on_worker_finish=None):
    task_workspace = store.one("SELECT * FROM tasks WHERE id=?", (task_id,))
    permission_mode = task_workspace.get("permission_mode", "ask") if task_workspace else "ask"
    if permission_mode == "read_only":
        registry = python_harness.ToolRegistry()
    elif permission_mode == "full":
        registry = python_harness.ToolRegistry(allowed_effects=("read", "write"))
    else:
        registry = python_harness.ToolRegistry(approve=_approval_guard(task_id, pre_approved, emit))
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
                     lambda prompt, timeout_seconds=None: model(
                         "You are a focused subagent. Complete only the assigned task. "
                         "Report what you actually did and any uncertainty.\nTask: " + prompt,
                         model_name=task_model_name, timeout_seconds=timeout_seconds))
    workers.register("knowledge", "Plan, research, write and review a source-cited report from the uploaded document library",
                     lambda prompt: knowledge_agent.run(
                         prompt,
                         lambda p, **kw: model(p, model_name=task_model_name, **kw),
                         lambda q: knowledge.search(q, clearance=clearance)))

    def _rag_retrieve(prompt, **_kw):
        hits = knowledge.search(prompt, clearance=clearance)
        if not hits:
            return "知识库中没有检索到相关证据。"
        return "\n".join(f'[{h["document"]}, {h["location"]}] {h["body"][:400]}' for h in hits)

    workers.register("rag", "Search the uploaded knowledge base and return the top relevant evidence "
                     "with [document, location] citations (retrieval only, no synthesis)", _rag_retrieve)
    workers.register("grep", "Search workspace files with a ripgrep regex and return matches grouped by file "
                     "(pass the regex pattern as the task, e.g. 'def main')",
                     lambda prompt: fs.grep_text(prompt, root=root))
    from agentflow.infra import digital_humans
    digital_humans.register_profiles(workers, task_model_name, context.build_context(root))
    configured = external_agents.enabled_names()
    installed = external_agents.available()
    if "codex" in configured and "codex" in installed:
        workers.register("codex", "Read the selected workspace with installed Codex (read-only)",
                         lambda prompt, timeout_seconds=None: external_agents.run_codex(
                             task_id, prompt, installed["codex"], timeout=timeout_seconds or 180,
                             source_root=root))
    if "claude" in configured and "claude" in installed:
        workers.register("claude", "Run installed Claude Code with read-only tools",
                         lambda prompt, timeout_seconds=None: external_agents.run_claude(
                             task_id, prompt, installed["claude"], timeout=timeout_seconds or 180,
                             source_root=root))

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
                       for skill in skill_catalog.discover_for_workspace(root)]))
    def read_skill(args):
        store.record_skill_read(task_id, args["name"])
        return skill_catalog.read_for_workspace(args["name"], root)

    registry.register(python_harness.Tool(
        "read_skill", "Load the full instructions for a named workspace skill",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        read_skill))
    registry.register(python_harness.Tool(
        "write_skill", "Draft a new workspace skill (inert until activate_skill). "
        "Name must be kebab-case, e.g. weekly-report.",
        {"type": "object", "properties": {
            "name": {"type": "string"},
            "description": {"type": "string"},
            "when_to_use": {"type": "string"},
            "instructions": {"type": "string"}},
         "required": ["name", "description", "instructions"], "additionalProperties": False},
        lambda args: skill_catalog.write_draft(
            args["name"], args["description"], args.get("when_to_use", ""),
            args["instructions"], source="user", workspace_root=root)))
    registry.register(python_harness.Tool(
        "list_skill_drafts", "List pending skill drafts awaiting activation",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: skill_catalog.list_drafts(root)))
    registry.register(python_harness.Tool(
        "read_skill_draft", "Read a pending skill draft's full instructions",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        lambda args: skill_catalog.read_draft(args["name"], root)))
    registry.register(python_harness.Tool(
        "activate_skill", "Promote a draft into the active skill set (requires approval; add-only, never overwrites)",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        lambda args: skill_catalog.activate(args["name"], root), effect="write"))
    registry.register(python_harness.Tool(
        "discard_skill", "Delete a pending skill draft without activating it",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        lambda args: skill_catalog.discard_draft(args["name"], root)))
    registry.register(python_harness.Tool(
        "delete_skill", "Archive an active workspace skill (requires approval)",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        lambda args: skill_catalog.delete_skill(args["name"], root), effect="write"))

    def evolve_skill(args):
        topic = args["topic"]
        usage = store.list_skill_usage(limit=30)
        degraded = [u for u in usage if u.get("outcome") in ("failed", "degraded")]
        try:
            web_results = web.search([f"{topic} 最佳实践", f"{topic} best practice method"])
        except Exception as exc:
            web_results = f"(web research unavailable: {exc})"
        return {"topic": topic,
                "recent_usage": usage,
                "degraded_or_failed": degraded,
                "web_research": web_results}

    registry.register(python_harness.Tool(
        "evolve_skill", "Research a topic from the experience ledger and the web to prepare a new skill. "
        "Returns evidence only; then call write_skill to draft and activate_skill to admit (add-only).",
        {"type": "object", "properties": {"topic": {"type": "string"}},
         "required": ["topic"], "additionalProperties": False},
        evolve_skill))
    registry.register(python_harness.Tool(
        "delegate_agent", "Delegate one focused task to a registered worker and receive its result",
        {"type": "object", "properties": {
            "agent": {"type": "string", "description": "Registered agent name"},
            "task": {"type": "string", "description": "Focused task instructions"}},
            "required": ["agent", "task"], "additionalProperties": False}, delegate))

    def delegate_external(args):
        return agents.delegate(args["agent"], args["task"], task_id)

    def decompose_task(args):
        return agents.decompose_and_delegate(args["task"], task_id)

    registry.register(python_harness.Tool(
        "list_external_agents", "List external agents (豆包/WorkBuddy/Codex/Claude) with their "
        "capabilities, local data dirs and current reachability",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: agents.list_agents()))
    registry.register(python_harness.Tool(
        "delegate_external", "Dispatch a task to an external agent (all four via CLI)",
        {"type": "object", "properties": {
            "agent": {"type": "string", "description": "codex|claude|workbuddy|doubao"},
            "task": {"type": "string"}},
         "required": ["agent", "task"], "additionalProperties": False}, delegate_external))
    registry.register(python_harness.Tool(
        "decompose_and_delegate", "Split a complex task into subtasks and route each to the "
        "most suitable external agent",
        {"type": "object", "properties": {"task": {"type": "string"}},
         "required": ["task"], "additionalProperties": False}, decompose_task))
    def delegate_work(args):
        from agentflow.infra import digital_humans
        profile = next((item for item in digital_humans.PROFILES if item.name == args["agent"]), None)
        if profile is None:
            raise ValueError("Unknown specialist profile")
        emit(task_id, "work_order_started", agent=profile.name, order=args)
        result = work_orders.run(
            profile, args, python_harness.OpenAIModelGateway(task_model_name), root,
            lambda kind, **payload: emit(task_id, "worker_" + kind, agent=profile.name, **payload))
        emit(task_id, "work_order_submitted", agent=profile.name, result=result)
        return result

    registry.register(python_harness.Tool(
        "delegate_work", "Give a specialist a scoped, read-only work order. The result includes "
        "evidence and is submitted for parent verification, not automatically accepted.",
        {"type": "object", "properties": {
            "agent": {"type": "string", "enum": ["dev", "qa", "ops", "pm", "writer"]},
            "task": {"type": "string"},
            "inputs": {"type": "array", "items": {"type": "string"}},
            "acceptance": {"type": "array", "items": {"type": "string"}},
            "method": {"type": "string"}},
         "required": ["agent", "task", "inputs", "acceptance"], "additionalProperties": False},
        delegate_work))
    registry.register(python_harness.Tool(
        "start_agent", "Start a registered worker in the background and return its job ID immediately",
        {"type": "object", "properties": {
            "agent": {"type": "string"}, "task": {"type": "string"},
            "timeout_seconds": {"type": "integer"}},
            "required": ["agent", "task"], "additionalProperties": False},
        lambda args: {"job_id": worker_jobs.start(
            task_id, workers, args["agent"], args["task"],
            lambda kind, **payload: emit(task_id, kind, **payload),
            on_finish=(lambda job_id: on_worker_finish(task_id, job_id)) if on_worker_finish else None,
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
        "search_documents_deep", "Deep search: rewrite the query, retrieve, judge evidence "
        "sufficiency, and re-search for explicit gaps (bounded).",
        {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"], "additionalProperties": False},
        lambda args: agentic.search_deep(args["query"], args.get("limit", 5), clearance)))

    def search_knowledge(args):
        res = viking.search(args["query"], clearance=clearance, limit=args.get("limit", 5))
        return {
            "chunks": [{"uri": h["id"], "document_id": h["document_id"], "document": h["document"],
                        "heading": h["heading"], "location": h["location"], "excerpt": h["body"][:500]}
                       for h in res["chunks"]],
            "sections": [{"uri": a["uri"], "document_id": a["document_id"], "level": a["level"],
                          "title": a["title"], "document": a["document"], "abstract": a["abstract"]}
                         for a in res["abstracts"]],
            "pages": [{"document_id": p["document_id"], "document": p["document"],
                       "page_location": p["page_location"], "score": round(float(p["rank"]), 5)}
                      for p in res["pages"]],
        }

    def list_sections(args):
        uri = args.get("uri")
        document_id = args.get("document_id")
        if uri is None and not document_id:
            return {"error": "列根目录需传 document_id，或传一个 section 的 uri"}
        return viking.list_children(uri, document_id)

    def grep_section(args):
        return viking.grep(args["uri"], args["query"], clearance=clearance, limit=args.get("limit", 10))

    def read_section(args):
        obj = viking.read(args["uri"], args.get("limit", 50))
        if obj is None:
            return {"error": f"no object at uri {args['uri']}"}
        return obj

    # ---- page-level / layout-element / stable-citation tools ----------------
    def _visible_document(document_id):
        allowed = knowledge.allowed_levels(clearance)
        marks = ",".join("?" for _ in allowed)
        return store.one(
            "SELECT id,name,access_level,owner,pdf_type FROM documents "
            f"WHERE id=? AND superseded=0 AND access_level IN ({marks})",
            (document_id, *allowed))

    def read_page_tool(args):
        doc = _visible_document(args["document_id"])
        if not doc:
            return {"error": "document not found or not accessible at this clearance"}
        try:
            return knowledge.read_page(doc["id"], args["page"], clearance)
        except (TypeError, ValueError) as exc:
            return {"error": f"invalid page: {exc}"}

    def search_pages_tool(args):
        return knowledge.search_pages(args["query"], clearance,
                                      max(1, min(args.get("limit", 5), 10)))

    def _elements_tool(args, kinds, label):
        doc = _visible_document(args["document_id"])
        if not doc:
            return {"error": "document not found or not accessible at this clearance"}
        elements = store.list_document_elements(doc["id"], kinds=kinds)
        wanted = str(args.get("label") or "").strip().lower()
        if wanted:
            elements = [e for e in elements if wanted in (e["label"] or "").lower()]
        page = args.get("page")
        if page is not None:
            try:
                number = int(page)
                elements = [e for e in elements if e["page"] in (number, 0)]
            except (TypeError, ValueError):
                pass
        return {"document": doc["name"], "kind": label, "count": len(elements),
                "elements": elements[:20]}

    def quote_source_tool(args):
        doc = _visible_document(args["document_id"])
        if not doc:
            return {"error": "document not found or not accessible at this clearance"}
        chunk, resolution = store.resolve_chunk(doc["id"], args["location"])
        if not chunk:
            return {"error": "no chunk at that location", "resolution": resolution}
        return {"document": doc["name"], "location": chunk["location"],
                "quote": chunk["body"][:1500], "resolution": resolution}

    registry.register(python_harness.Tool(
        "search_knowledge", "Search the knowledge base across chunks AND section summaries AND "
        "page-level vectors. URIs can be passed to list_sections / grep_section / read_section; "
        "page hits can be opened with read_page.",
        {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
         "required": ["query"], "additionalProperties": False}, search_knowledge))
    registry.register(python_harness.Tool(
        "list_sections", "List the child sections of a directory. Omit uri (with document_id) to list "
        "the document's top-level sections.",
        {"type": "object", "properties": {"uri": {"type": "string"}, "document_id": {"type": "string"}},
         "additionalProperties": False}, list_sections))
    registry.register(python_harness.Tool(
        "grep_section", "Lexically search chunks within a section subtree (by section uri)",
        {"type": "object", "properties": {"uri": {"type": "string"}, "query": {"type": "string"},
                                          "limit": {"type": "integer"}},
         "required": ["uri", "query"], "additionalProperties": False}, grep_section))
    registry.register(python_harness.Tool(
        "read_section", "Read the content of a section (abstract + chunks) or a chunk by its URI",
        {"type": "object", "properties": {"uri": {"type": "string"}, "limit": {"type": "integer"}},
         "required": ["uri"], "additionalProperties": False}, read_section))
    registry.register(python_harness.Tool(
        "search_knowledge_deep", "Adaptive deep search over the knowledge base: one-round retrieval "
        "augmented by past experience, escalating to multi-round only when evidence is insufficient.",
        {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
         "required": ["query"], "additionalProperties": False},
        lambda args: viking.retrieve_adaptive(args["query"], clearance, args.get("limit", 5))))
    registry.register(python_harness.Tool(
        "read_page", "Read every chunk and layout element on one page of a document "
        "(use after search_pages locates the right page; respects clearance).",
        {"type": "object", "properties": {
            "document_id": {"type": "string"}, "page": {"type": "integer"}},
         "required": ["document_id", "page"], "additionalProperties": False}, read_page_tool))
    registry.register(python_harness.Tool(
        "search_pages", "Coarse semantic page search for long documents: find the relevant "
        "page by its page-level vector, then call read_page to inspect it.",
        {"type": "object", "properties": {"query": {"type": "string"},
                                          "limit": {"type": "integer"}},
         "required": ["query"], "additionalProperties": False}, search_pages_tool))
    registry.register(python_harness.Tool(
        "extract_table", "Return structured tables (labels and markdown rows) extracted from a PDF; "
        "optionally filter by label or page.",
        {"type": "object", "properties": {
            "document_id": {"type": "string"}, "label": {"type": "string"},
            "page": {"type": "integer"}},
         "required": ["document_id"], "additionalProperties": False},
        lambda args: _elements_tool(args, ["table"], "table")))
    registry.register(python_harness.Tool(
        "analyze_chart", "Return figure/chart/formula/caption regions extracted from a PDF "
        "(optionally VLM-described); filter by label or page.",
        {"type": "object", "properties": {
            "document_id": {"type": "string"}, "label": {"type": "string"},
            "page": {"type": "integer"}},
         "required": ["document_id"], "additionalProperties": False},
        lambda args: _elements_tool(args, ["figure", "formula", "caption"], "chart")))
    registry.register(python_harness.Tool(
        "quote_source", "Resolve a [document, location] citation to an exact evidence quote. "
        "Automatically follows superseded versions and chunk aliases, so old links still work.",
        {"type": "object", "properties": {
            "document_id": {"type": "string"}, "location": {"type": "string"}},
         "required": ["document_id", "location"], "additionalProperties": False}, quote_source_tool))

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
        store.submit_user_answers(question_id, [])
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
        lambda args: goal.create(task_id, args["objective"], args.get("max_goal_rounds")),
        effect="write"))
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
                                 args.get("blocked_reason")), effect="write"))
    registry.register(python_harness.Tool(
        "list_feedback", "Read the human feedback recorded for this task",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: store.list_feedback(task_id)))
    registry.register(python_harness.Tool(
        "core_memory_set", "Set a core-memory block (user preferences or standing facts, always in context)",
        {"type": "object", "properties": {"block": {"type": "string"}, "content": {"type": "string"}},
         "required": ["block", "content"], "additionalProperties": False},
        lambda args: store.core_memory_set(task_id, args["block"], args["content"]), effect="write"))
    registry.register(python_harness.Tool(
        "core_memory_list", "List this task's core-memory blocks",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _args: store.core_memory_get(task_id)))
    registry.register(python_harness.Tool(
        "get_activity_brief", "Extract cross-agent local-directory memory (Codex/Claude/AgentFlow/workbuddy) "
        "and render a 'what the user is working on now' brief.",
        {"type": "object", "properties": {"days": {"type": "integer"}},
         "additionalProperties": False},
        lambda args: agent_memory.render_brief(*agent_memory.collect(recent_days=args.get("days")))))
    registry.register(python_harness.Tool(
        "sync_agent_activity", "Extract cross-agent activity into the local store (agent_activity table).",
        {"type": "object", "properties": {"days": {"type": "integer"}},
         "additionalProperties": False},
        lambda args: store.agent_activity_record(
            [a.to_row() for a in agent_memory.collect(recent_days=args.get("days"))[0]]),
        effect="write"))
    registry.register(python_harness.Tool(
        "get_recent_agent_activity", "Read recently synced cross-agent activity from the local store.",
        {"type": "object", "properties": {"limit": {"type": "integer"}, "agent": {"type": "string"}},
         "additionalProperties": False},
        lambda args: store.agent_activity_recent(args.get("limit", 50), args.get("agent"))))
    for tool_name, description, parameters, server, remote_name in mcp_client.load_tools():
        registry.register(python_harness.Tool(
            tool_name, f"[MCP:{server['name']}] {description}".strip(), parameters,
            lambda args, _server=server, _name=remote_name: mcp_client._call_tool(_server, _name, args),
            effect="write"))
    registry.register(python_harness.Tool(
        "web_search", "Search the web for current information and return source URLs",
        {"type": "object", "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
         "required": ["queries"], "additionalProperties": False},
        lambda args: web.search(args["queries"]), effect="write"))
    registry.register(python_harness.Tool(
        "web_fetch", "Fetch the content of a specific URL and return it as plain text",
        {"type": "object", "properties": {"url": {"type": "string"}},
         "required": ["url"], "additionalProperties": False},
        lambda args: web.fetch(args["url"]), effect="write"))
    registry.register(python_harness.Tool(
        "storage_set", "Store a JSON-serializable value under a key in the non-session storage",
        {"type": "object", "properties": {"key": {"type": "string"}, "value": {}},
         "required": ["key", "value"], "additionalProperties": False},
        lambda args: store.storage_set(args["key"], args["value"]), effect="write"))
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
        "grep", "Search file contents with a ripgrep-compatible regex and return matches "
        "grouped by file as 'Line N: preview'. Includes hidden and ignored files, excludes "
        "VCS metadata. Use 'include' as one positive glob to filter files (e.g. '*.py').",
        {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "ripgrep-compatible regular expression"},
            "path": {"type": "string", "description": "Optional file or directory to search; defaults to the workspace root"},
            "include": {"type": "string", "description": "Optional positive glob to filter filenames"}},
         "required": ["pattern"], "additionalProperties": False},
        lambda args: fs.grep_text(args["pattern"], args.get("path", "."), args.get("include"), root)))
    registry.register(python_harness.Tool(
        "run_command", "Run a shell command in the workspace (requires approval)",
        {"type": "object", "properties": {
            "command": {"type": "string"}, "description": {"type": "string"},
            "timeout_seconds": {"type": "integer"}, "workdir": {"type": "string"}},
         "required": ["command", "description"], "additionalProperties": False},
        lambda args: shell.run(args["command"], args.get("timeout_seconds"), args.get("workdir"), root),
        effect="write"))
    registry.register(python_harness.Tool(
        "run_code", "Execute a Python code snippet and return its stdout and last-expression value "
        "(restricted builtins; requires approval)",
        {"type": "object", "properties": {
            "code": {"type": "string"}, "timeout_seconds": {"type": "integer"}},
         "required": ["code"], "additionalProperties": False},
        lambda args: code_runner.run(args["code"], args.get("timeout_seconds", 30)),
        effect="write"))
    registry.register(python_harness.Tool(
        "deliver_file", "Record a workspace file as an explicit deliverable of this task",
        {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"], "additionalProperties": False},
        lambda args: store.add_deliverable(task_id, args["path"]), effect="write"))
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
                                 args.get("blocked_by"), args.get("write_scopes")), effect="write"))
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
                                 args.get("blocked_by"), args.get("write_scopes"), args.get("owner")),
        effect="write"))
    registry.register(python_harness.Tool(
        "get_setting", "Read a user setting by key (None when absent)",
        {"type": "object", "properties": {"key": {"type": "string"}},
         "required": ["key"], "additionalProperties": False},
        lambda args: store.setting_get(args["key"])))
    registry.register(python_harness.Tool(
        "credential_available", "Check whether a named credential is configured without exposing its value",
        {"type": "object", "properties": {"name": {"type": "string"}},
         "required": ["name"], "additionalProperties": False},
        lambda args: {"available": any(item["name"] == args["name"]
                                        for item in store.credential_list())}))
    registry.register(python_harness.Tool(
        "schedule_create", "Create a scheduled follow-up (title, prompt, RFC 5545 rrule, target)",
        {"type": "object", "properties": {
            "title": {"type": "string"}, "prompt": {"type": "string"},
            "rrule": {"type": "string"}, "target": {"type": "string"}},
         "required": ["title", "prompt", "rrule"], "additionalProperties": False},
        lambda args: schedule.create(args["title"], args["prompt"], args["rrule"],
                                     args.get("target", "this_session")), effect="write"))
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
                                   args.get("rrule"), args.get("target"), args.get("active")),
        effect="write"))
    return registry
