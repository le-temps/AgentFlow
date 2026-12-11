"""Small, explicit multi-agent workflow with durable events."""

import json
import os
import re
import threading
import time

from agentflow import tools

from agentflow.delegation import worker_jobs

from agentflow.infra import cancellation, context, workspace

from agentflow.memory import goal

from agentflow.persistence import store

from agentflow.retrieval import citations, conflicts, knowledge, trace

from agentflow.runtime import compaction, harness, python_harness

from agentflow.workflow import agents
from agentflow.runtime.gateway import model

_running = set()
_lock = threading.Lock()
_cancel_tokens: dict[str, "cancellation.CancellationToken"] = {}


def cancel(task_id: str, reason: str = "Turn cancelled") -> None:
    """Stop a running turn at the next model/tool boundary (DSH session.cancel).

    Cancels the task's token (aborting the in-flight streamed model call) and
    marks the task cancelled so the loop settles it as paused.
    """
    with _lock:
        token = _cancel_tokens.get(task_id)
        if token is not None:
            token.cancel(reason)
    store.run("UPDATE tasks SET cancel_requested=1 WHERE id=?", (task_id,))


def emit(task_id, kind, **payload):
    store.event(task_id, kind, payload)


def _trace_writer(task_id, stage, payload):
    """Bridge retrieval-stage traces into the durable events log."""
    try:
        emit(task_id, "retrieval_stage", stage=stage, **payload)
    except Exception:
        pass


trace.set_event_writer(_trace_writer)


def _record_usage(task_id, outcome):
    """Best-effort experience-ledger write; never blocks or fails task completion."""
    try:
        store.record_skill_usage(task_id, outcome)
    except Exception:
        pass


def _hit_context(h):
    """A retrieved chunk's 'document › section path' label (chunk context completion).

    Prepending this lets the model place a single chunk back into its document
    instead of reading it as a floating fragment.
    """
    document = str(h.get("document") or "")
    path = h.get("heading_path") or ""
    if isinstance(path, str) and path.startswith("["):
        try:
            parts = json.loads(path)
            if isinstance(parts, list) and parts:
                path = " › ".join(str(p) for p in parts)
        except Exception:
            path = ""
    return f"{document} › {path}" if path else document


def source_excerpts(hits):
    if not hits:
        return "知识库中没有足够证据完成该任务。"
    return "以下仅列出检索到的原文证据，尚未形成可靠结论：\n" + "\n".join(
        f'《{_hit_context(h)}》 [{h["document"]}, {h["location"]}] {h["body"][:240]}' for h in hits[:5])


def citation_refs(text):
    """Extract AgentFlow citations `[document, location]`, ignoring bibliography refs.

    A location must carry a segment marker (char/page/paragraph/text/markdown/第/页/行);
    plain numeric references like ``[33]`` or ``[59, 39]`` from a paper's bibliography
    are not AgentFlow citations and must not trigger citation rejection.
    """
    refs = set()
    for name, location in re.findall(r"\[([^,\]\n]+),\s*([^\]\n]+)\]", text):
        name, location = name.strip(), location.strip()
        if _LOCATION_MARK.search(location):
            refs.add((name, location))
    return refs


_LOCATION_CHAR = re.compile(r"char\s*(\d+)", re.IGNORECASE)
_LOCATION_MARK = re.compile(r"char|page|paragraph|text|markdown|第|页|行", re.IGNORECASE)


def _location_matches(cited: str, valid: str) -> bool:
    """Match a model-cited location against a retrieval location.

    Retrieval stores locations as "<segment>, char <N>" (e.g. "text, char 1",
    "page 3, char 401"). Models often drop the "<segment>, " prefix and cite
    just "char <N>". Match on the character offset; require the segment label
    to match only when the citation actually provides one, so "char 1" is
    accepted for "text, char 1" while a wrong filename, wrong offset, or a
    mismatched label is still rejected.
    """

    def key(location):
        loc = (location or "").strip().lower()
        match = _LOCATION_CHAR.search(loc)
        if not match:
            return (loc, None)
        label = loc[:match.start()].strip(" ,").strip()
        return (label, int(match.group(1)))

    cited_label, cited_char = key(cited)
    valid_label, valid_char = key(valid)
    return (cited_char is not None
            and valid_char == cited_char
            and (not cited_label or cited_label == valid_label))


def invoke(task_id, role, input_text, on_delta=None, search=knowledge.search, cancel_token=None, json_mode=False):
    started = time.perf_counter()
    task_model = store.one("SELECT * FROM tasks WHERE id=?", (task_id,))
    model_name = (task_model or {}).get("model_name") or os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    if role == "researcher":
        model_name = "local_fts"
    emit(task_id, "agent_call", agent=role, input=input_text, model=model_name)
    try:
        response = agents.invoke(agents.AgentRequest(role=role, input=input_text),
                                 lambda prompt, **kwargs: model(prompt, model_name=model_name,
                                                                cancel_token=cancel_token, json_mode=json_mode, **kwargs),
                                 search, on_delta)
    except Exception as exc:
        emit(task_id, "agent_error", agent=role, error=str(exc),
             duration_ms=round((time.perf_counter() - started) * 1000))
        raise
    emit(task_id, "agent_result", agent=role, output=response.output,
         sources=response.sources, duration_ms=round((time.perf_counter() - started) * 1000))
    return response


def create(goal, require_plan_approval=False, access_level="public", mode="task",
           workspace_id="agentflow", model_name=None, permission_mode="ask", origin=""):
    if mode not in {"auto", "agent", "chat", "task", "delegate"}:
        raise ValueError(f"Unsupported mode: {mode}")
    if permission_mode not in {"read_only", "ask", "full"}:
        raise ValueError(f"Unsupported permission mode: {permission_mode}")
    task_id = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status,plan_approval_required,access_level,mode,workspace_id,model_name,permission_mode) "
              "VALUES(?,?,'queued',?,?,?,?,?,?)", (task_id, goal, int(require_plan_approval),
                                                  access_level, mode, workspace_id, model_name, permission_mode))
    store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user',?)",
              (store.new_id(), task_id, goal))
    emit(task_id, "task_created", goal=goal, origin=origin)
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
    with _lock:
        task = store.one("SELECT route,cancel_requested FROM tasks WHERE id=?", (task_id,))
        if not task or task["route"] != "agent" or task["cancel_requested"]:
            return
        job = worker_jobs.get(task_id, job_id)
        if job["status"] not in {"completed", "failed", "timed_out"}:
            return
        body = json.dumps({"job_id": job_id, "agent": job["agent"],
                           "status": job["status"], "result": job["result"],
                           "error": job["error"]}, ensure_ascii=False)
        message_id = store.new_id()
        if task_id in _running:
            store.run("INSERT INTO pending_messages(id,task_id,body,mode,role) "
                      "VALUES(?,?,?,'agent','worker')", (message_id, task_id, body))
        else:
            store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'worker',?)",
                      (message_id, task_id, body))
            store.run("UPDATE tasks SET mode='agent',status='queued',result='' WHERE id=?", (task_id,))
            _running.add(task_id)
            threading.Thread(target=_work, args=(task_id,), daemon=True).start()
    emit(task_id, "worker_result_delivered", job_id=job_id, message_id=message_id)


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


def _compact_for_turn(task_id, item):
    """Token-pressure compaction shared by chat/knowledge routes.

    The agent route compacts inside the harness loop (``run_turn_recovering``);
    chat and knowledge routes build their prompt from ``_context_messages``, so
    they compact here instead of letting their prompt grow without bound.
    """
    messages = item["messages"]
    through = max(0, min(int(item.get("conversation_summary_through") or 0), len(messages)))
    summary = item.get("conversation_summary") or ""
    pending = messages[through:]
    config = compaction.CompactionConfig.from_env()
    if not compaction.should_compact(pending, config):
        return item
    gateway = python_harness.OpenAIModelGateway(item.get("model_name"))
    emit(task_id, "compaction_started", message_count=len(pending))
    try:
        new_summary, recent = compaction.compact(gateway, pending, summary, config)
    except Exception as exc:
        emit(task_id, "compaction_failed", error=str(exc))
        return item
    next_through = len(messages) - len(recent)
    store.run("UPDATE tasks SET conversation_summary=?,conversation_summary_through=? WHERE id=?",
              (new_summary, next_through, task_id))
    emit(task_id, "compaction_completed", message_count=next_through,
         summary_length=len(new_summary))
    item["conversation_summary"] = new_summary
    item["conversation_summary_through"] = next_through
    return item


def _work(task_id):
    """Bind retrieval traces to this task for the whole turn, then run the workflow."""
    trace_token = trace.install_task(task_id)
    try:
        _work_inner(task_id)
    finally:
        trace.reset_task(trace_token)


def _work_inner(task_id):
    try:
        store.run("UPDATE tasks SET status='running' WHERE id=?", (task_id,))
        token = cancellation.CancellationToken()
        with _lock:
            _cancel_tokens[task_id] = token
        item = store.task(task_id)
        emit(task_id, "turn_started", message_count=len(item["messages"]))
        decision = harness.decide(item.get("mode") or "task", _context_messages(item))
        store.run("UPDATE tasks SET route=? WHERE id=?", (decision.route, task_id))
        emit(task_id, "route_selected", route=decision.route, reason=decision.reason)
        if decision.route == "agent":
            _agent_turn(task_id, item)
            return
        if decision.route == "chat":
            _chat_turn(task_id, item)
            return
        if decision.route == "delegate":
            _delegate_turn(task_id, item)
            return
        emit(task_id, "worker_dispatched", worker="knowledge", route=decision.route)
        search = lambda q: knowledge.search(q, clearance=item.get("access_level") or "public")
        item = _compact_for_turn(task_id, item)
        plan = item["plan"]
        if not plan:
            history = "\n".join(f'{m["role"]}: {m["body"]}' for m in _context_messages(item))
            try:
                raw = invoke(task_id, "planner", "Return ONLY a JSON object with a \"steps\" array of 2-4 plain strings, "
                             'like {"steps": ["第一步做什么", "第二步做什么"]}. '
                             "Each element must be a plain string. "
                             f"Include research and a final deliverable. Conversation:\n{history}",
                             cancel_token=token, json_mode=True,
                             on_delta=lambda text: emit(task_id, "plan_delta", text=text)).output
                parsed = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
                # json_mode (response_format json_object) wraps the array under a key.
                if isinstance(parsed, dict):
                    for key in ("steps", "plan", "result", "list"):
                        if isinstance(parsed.get(key), list):
                            parsed = parsed[key]
                            break
                if isinstance(parsed, list):
                    # Accept both plain strings and {"step":...} objects; normalize to strings.
                    steps = []
                    for entry in parsed:
                        if isinstance(entry, str):
                            steps.append(entry.strip())
                        elif isinstance(entry, dict):
                            step = str(entry.get("step") or entry.get("title")
                                       or entry.get("description") or entry.get("name") or "").strip()
                            if step:
                                steps.append(step)
                    plan = [s for s in steps if s]
                    if not plan:
                        raise ValueError("Planner returned an empty plan")
                else:
                    raise ValueError("Planner returned an invalid plan")
            except python_harness.TurnCancelled:
                raise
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
        context = "\n".join(f'《{_hit_context(h)}》 [{h["document"]}, {h["location"]}] {h["body"]}' for h in unique)
        # Deterministic cross-document conflict detection BEFORE generation: a
        # Writer prompt alone tends to silently resolve contradictory numbers,
        # dates or versions. Emit it as an event and hand it to the Writer.
        conflicts_found = conflicts.detect(unique)
        if conflicts_found:
            emit(task_id, "evidence_conflicts", count=len(conflicts_found),
                 conflicts=conflicts_found[:6])
        conflict_hint = conflicts.format_for_prompt(conflicts_found)
        if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
            store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
            emit(task_id, "paused", after_step=len(plan))
            return
        history = "\n".join(f'{m["role"]}: {m["body"]}' for m in _context_messages(item))
        emit(task_id, "agent_started", agent="writer", input=item["goal"])
        try:
            if unique:
                writer_prompt = ("根据证据完成目标。要求：\n"
                                 "1. 每个事实性结论之后，紧跟其证据引用 [文件名, 位置]；"
                                 "不要粘贴原文或大段引用，只给这个引用链接，让用户点开查看原文。\n"
                                 "2. 不得编造引用；若某个说法没有证据支撑，明确写「（未在资料中找到依据）」。\n"
                                 "3. 若多条证据对同一问题结论矛盾，并列呈现并明确指出冲突"
                                 "（如「注：A 文档说…，B 文档说…」），不要擅自选一个。\n"
                                 f'Conversation:\n{history}\nGoal: {item["goal"]}\nPlan: {plan}\n'
                                 f'{conflict_hint}\nEvidence:\n{context}')
            else:
                # No evidence found: ask the writer to reply naturally while
                # honestly reporting the miss, instead of fabricating an answer
                # from its own knowledge and streaming it before a late swap.
                writer_prompt = ("知识库中没有检索到与该目标相关的任何证据。请在用户的语言中如实回复："
                                 "知识库中没有找到相关资料，因此无法基于上传的文档回答。"
                                 "不要依据你自己的常识编造答案，也不要编造任何引用或出处。\n"
                                 f'Conversation:\n{history}\nGoal: {item["goal"]}')
            draft = invoke(task_id, "writer", writer_prompt, cancel_token=token,
                           on_delta=lambda text: emit(task_id, "draft_delta", text=text)).output
        except python_harness.TurnCancelled:
            raise
        except Exception as exc:
            emit(task_id, "degraded", agent="writer", reason=str(exc), route="source_excerpts")
            draft = "模型不可用。" + source_excerpts(unique)
        emit(task_id, "agent_completed", agent="writer", output=draft)
        emit(task_id, "agent_started", agent="reviewer", input=draft)
        try:
            raw = invoke(task_id, "reviewer", "Review the draft against goal and evidence. Return ONLY JSON with keys "
                         '"approved" (boolean), "reason" (string), "revision" (string), '
                         '"follow_up_query" (string, empty unless more evidence is needed). '
                         "Checks: (1) every citation must genuinely support the claim it is attached to "
                         "(reject decorative citations); (2) conflicting evidence must be surfaced, not "
                         "silently resolved; (3) unsupported claims must be revised or marked as uncertainty; "
                         "(4) the draft must cite [filename, location] links instead of pasting large source excerpts.\n"
                         f'Goal: {item["goal"]}\nEvidence:\n{context}\nDraft:\n{draft}',
                         cancel_token=token, json_mode=True).output
            verdict = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
            if not isinstance(verdict, dict) or not isinstance(verdict.get("approved"), bool):
                raise ValueError("Reviewer returned an invalid verdict")
        except python_harness.TurnCancelled:
            raise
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
                                   f"[filename, location]. Goal: {item['goal']}\nDraft:\n{draft}\nNew evidence:\n{extra}",
                                   cancel_token=token).output
                    emit(task_id, "agent_completed", agent="writer", output=draft, revision=True)
                    emit(task_id, "agent_started", agent="reviewer", input=draft, revision=True)
                    checked = invoke(task_id, "reviewer", "Review this revised draft against the goal and all evidence. "
                                     'Return ONLY JSON with keys "approved" (boolean), "reason" (string), '
                                     '"revision" (string), "follow_up_query" (empty string). '
                                     "Reject unsupported or decorative citations and unresolved conflicts.\n"
                                     f'Goal: {item["goal"]}\nEvidence:\n{context}\n{extra}\nDraft:\n{draft}',
                                     cancel_token=token, json_mode=True).output
                    final_verdict = json.loads(checked.strip().removeprefix("```json").removesuffix("```").strip())
                    if not isinstance(final_verdict, dict) or not isinstance(final_verdict.get("approved"), bool):
                        raise ValueError("Reviewer returned an invalid revised verdict")
                    emit(task_id, "agent_completed", agent="reviewer", recheck=True, **final_verdict)
                    revised = final_verdict["approved"]
                    if not revised:
                        draft = source_excerpts(unique + more)
                        revised = True
                except python_harness.TurnCancelled:
                    raise
                except Exception as exc:
                    emit(task_id, "degraded", agent="revision", reason=str(exc), route="source_excerpts")
                    draft = source_excerpts(unique + more)
                    revised = True
        result = (draft if revised or (verdict["approved"] and not more) else
                  str(verdict.get("revision") or "").strip() or source_excerpts(unique))
        valid_refs = {(h["document"], h["location"]) for h in unique + more}
        cited_refs = citation_refs(result)
        invalid_refs = sorted(
            (name, location) for name, location in cited_refs
            if not any(vname == name and _location_matches(location, vlocation)
                       for vname, vlocation in valid_refs)
        )
        if invalid_refs or (valid_refs and not cited_refs):
            emit(task_id, "citation_rejected", invalid=invalid_refs,
                 missing=bool(valid_refs and not cited_refs))
            result = source_excerpts(unique + more)
        # Sentence-level claim verification: the gate above only proves that a
        # [file, location] label points at a real chunk. This additionally
        # checks whether the sentence carrying the label is supported by that
        # chunk's text ("decorative citation" / "wrong number with a real
        # citation"). Default is observational so the existing gate stays the
        # sole judge; AGENTFLOW_CLAIM_VERIFY_STRICT=1 downgrades unsupported
        # answers to raw excerpts as an opt-in hard gate.
        claim_report = citations.verify(result, unique + more)
        emit(task_id, "claim_verification", mode=claim_report["mode"],
             checked=claim_report["checked"], supported=claim_report["supported"],
             supported_ratio=claim_report["supported_ratio"],
             unsupported=[{"claim": r["claim"], "score": r["score"]}
                          for r in claim_report["unsupported"][:6]])
        if (os.getenv("AGENTFLOW_CLAIM_VERIFY_STRICT") == "1"
                and claim_report["checked"] and claim_report["unsupported"]):
            emit(task_id, "claim_rejected", count=len(claim_report["unsupported"]))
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
    except python_harness.TurnCancelled:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused", reason="cancelled")
    except Exception as exc:
        store.run("UPDATE tasks SET status='failed' WHERE id=?", (task_id,))
        emit(task_id, "failed", error=str(exc))
    finally:
        with _lock:
            if _cancel_tokens.get(task_id) is token:
                _cancel_tokens.pop(task_id, None)
        queued = None
        with _lock:
            _running.discard(task_id)
            queued = store.consume_pending_messages(task_id)
            if queued:
                emit(task_id, "messages_accepted", count=queued)
                _running.add(task_id)
                threading.Thread(target=_work, args=(task_id,), daemon=True).start()
        if not queued:
            status = store.one("SELECT status FROM tasks WHERE id=?", (task_id,))
            if status and status["status"] in {"completed", "failed"}:
                _record_usage(task_id, status["status"])


def _agent_turn(task_id, item):
    """Bind retrieval traces to this task for the whole agent turn."""
    trace_token = trace.install_task(task_id)
    try:
        _agent_turn_inner(task_id, item)
    finally:
        trace.reset_task(trace_token)


def _agent_turn_inner(task_id, item):
    """Run the Python Harness loop while retaining AgentFlow's task log."""
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    emit(task_id, "agent_started", agent="personal_agent", input=item["goal"])
    saved = store.load_turn_checkpoint(task_id)
    pending = (saved["history"][-1] if saved and saved["history"] and
               saved["history"][-1].get("role") == "_pending_tool_calls" else None)
    resume_from = None
    pre_approved = {}
    if saved and pending is None:
        resume_from = (saved["step"], saved["history"])
    elif pending and pending.get("approval_id") and pending.get("calls"):
        approval = store.one("SELECT tool,arguments,decision FROM approvals "
                             "WHERE id=? AND task_id=?", (pending["approval_id"], task_id))
        call = pending["calls"][0]
        if approval and approval["decision"] is None:
            store.run("UPDATE tasks SET status='waiting_approval' WHERE id=?", (task_id,))
            return
        if approval and approval["tool"] == call["name"]:
            pre_approved[call["name"]] = approval["decision"]
            resume_from = (saved["step"], saved["history"])
    if pending and resume_from is None:
        store.run("UPDATE tasks SET status='failed' WHERE id=?", (task_id,))
        emit(task_id, "effect_unknown", reason="A pending tool call has no confirmed result; "
             "inspect the external state before retrying")
        return
    registry = _personal_tools(task_id, item.get("access_level") or "public", pre_approved)
    token = cancellation.CancellationToken()
    with _lock:
        _cancel_tokens[task_id] = token
    summary_through = max(0, min(int(item.get("conversation_summary_through") or 0), len(item["messages"])))
    compacted_count = 0
    def mark_compacted(count):
        nonlocal compacted_count
        compacted_count = count
    def checkpoint(step, history):
        store.save_turn_checkpoint(task_id, step, history)
        store.run("UPDATE tasks SET turn_step=? WHERE id=?", (step, task_id))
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
            cancel_token=token,
            summary=item.get("conversation_summary") or "",
            core_memory=core_memory, on_compacted=mark_compacted,
            checkpoint=checkpoint, resume_from=resume_from,
            config=compaction.CompactionConfig.from_env())
        next_through = summary_through + compacted_count
        if summary != (item.get("conversation_summary") or "") or next_through != summary_through:
            store.run("UPDATE tasks SET conversation_summary=?,conversation_summary_through=? WHERE id=?",
                      (summary, next_through, task_id))
    except python_harness.ApprovalPending as exc:
        # Deferred approval: the turn paused at a write tool; the checkpoint is
        # already saved, and the user decision resumes the turn.
        store.run("UPDATE tasks SET status='waiting_approval' WHERE id=?", (task_id,))
        emit(task_id, "approval_pending", approval_id=exc.approval_id, tool=exc.tool,
             step=exc.step)
        return
    except python_harness.TurnCancelled:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused", reason="cancelled")
        return
    except Exception as exc:
        emit(task_id, "agent_error", agent="personal_agent", error=str(exc))
        raise
    finally:
        with _lock:
            if _cancel_tokens.get(task_id) is token:
                _cancel_tokens.pop(task_id, None)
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


def _render_delegation(result: dict) -> str:
    """Format a decompose_and_delegate result into structured per-agent markdown."""
    parts = []
    for r in result.get("results", []):
        agent = r.get("agent", "")
        subtask = r.get("subtask", "")
        status = "✓ 完成" if r.get("ok") else "✗ 失败"
        body = (r.get("result") or r.get("error") or "").strip()
        parts.append(f"### {agent} · {status}\n**任务**：{subtask}\n\n{body}")
    return "\n\n---\n\n".join(parts) if parts else "委派未产生任何结果。"


def _delegate_turn(task_id, item):
    from agentflow.delegation import agents as delegation_agents
    token = cancellation.CancellationToken()
    with _lock:
        _cancel_tokens[task_id] = token
    text = ""
    try:
        emit(task_id, "agent_started", agent="delegator", input=item["goal"])
        try:
            result = delegation_agents.decompose_and_delegate(item["goal"], task_id, cancel_token=token)
            text = _render_delegation(result)
        except RuntimeError as exc:
            text = f"委派未执行：{exc}"
        emit(task_id, "agent_completed", agent="delegator", output=text)
    except python_harness.TurnCancelled:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused", reason="cancelled")
        return
    except Exception as exc:
        emit(task_id, "agent_error", agent="delegator", error=str(exc))
        raise
    finally:
        with _lock:
            if _cancel_tokens.get(task_id) is token:
                _cancel_tokens.pop(task_id, None)
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    for offset in range(0, len(text), 100):
        emit(task_id, "output_delta", text=text[offset:offset + 100])
    store.run("UPDATE tasks SET status='completed',result=? WHERE id=?", (text, task_id))
    store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'assistant',?)",
              (store.new_id(), task_id, text))
    emit(task_id, "completed", result=text)


def _personal_tools(task_id, clearance, pre_approved=None):
    """Build the personal-agent tool registry (delegates to tools.personal_tools)."""
    return tools.personal_tools(task_id, clearance, pre_approved,
                                emit=emit, model=model, on_worker_finish=_worker_finished)


def _chat_turn(task_id, item):
    item = _compact_for_turn(task_id, item)
    if store.one("SELECT cancel_requested FROM tasks WHERE id=?", (task_id,))["cancel_requested"]:
        store.run("UPDATE tasks SET status='paused' WHERE id=?", (task_id,))
        emit(task_id, "paused")
        return
    prompt = harness.conversation_prompt(_context_messages(item))
    emit(task_id, "agent_started", agent="assistant", input=item["goal"])
    token = cancellation.CancellationToken()
    with _lock:
        _cancel_tokens[task_id] = token
    try:
        result = invoke(task_id, "assistant", prompt, cancel_token=token,
                        on_delta=lambda text: emit(task_id, "draft_delta", text=text)).output.strip()
        if not result:
            raise ValueError("Model returned an empty reply")
    except Exception as exc:
        emit(task_id, "degraded", agent="assistant", reason=str(exc), route="error_message")
        result = "暂时无法连接对话模型。请检查模型配置后重试。"
    finally:
        with _lock:
            if _cancel_tokens.get(task_id) is token:
                _cancel_tokens.pop(task_id, None)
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
    if mode not in {"auto", "agent", "chat", "task", "delegate"}:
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
        store.clear_turn_checkpoint(task_id)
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
