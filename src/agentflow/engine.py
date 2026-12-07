"""Small, explicit multi-agent workflow with durable events."""

import json
import os
import threading
import urllib.request

from agentflow import knowledge, store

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


def create(goal):
    task_id = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status) VALUES(?,?,'queued')", (task_id, goal))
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
            raw = model("Return ONLY a JSON array of 2-4 actionable steps for this goal. "
                        f"Include research and a final deliverable. Conversation:\n{history}")
            plan = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
            if not isinstance(plan, list) or not all(isinstance(x, str) for x in plan):
                raise ValueError("Planner returned an invalid plan")
            store.run("UPDATE tasks SET plan=? WHERE id=?", (json.dumps(plan, ensure_ascii=False), task_id))
            emit(task_id, "plan", steps=plan, agent="planner")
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
            hits = knowledge.search(step + " " + item["goal"])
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
        draft = model("Complete the goal. Cite supplied documents as [filename, location]. "
                      "Do not invent citations; state uncertainty if evidence is missing.\n"
                      f'Conversation:\n{history}\nGoal: {item["goal"]}\nPlan: {plan}\nEvidence:\n{context}',
                      on_delta=lambda text: emit(task_id, "draft_delta", text=text))
        emit(task_id, "agent_completed", agent="writer", output=draft)
        emit(task_id, "agent_started", agent="reviewer", input=draft)
        raw = model("Review the draft against goal and evidence. Return ONLY JSON with keys "
                    '"approved" (boolean), "reason" (string), "revision" (string), '
                    '"follow_up_query" (string, empty unless more evidence is needed). '
                    "Revise unsupported claims or state uncertainty.\n"
                    f'Goal: {item["goal"]}\nEvidence:\n{context}\nDraft:\n{draft}')
        verdict = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
        emit(task_id, "agent_completed", agent="reviewer", **verdict)
        follow_up = verdict.get("follow_up_query", "").strip()
        if follow_up:
            plan.append(f"补查：{follow_up}")
            store.run("UPDATE tasks SET plan=?,cursor=? WHERE id=?",
                      (json.dumps(plan, ensure_ascii=False), len(plan) - 1, task_id))
            emit(task_id, "replanned", reason=verdict.get("reason", ""), steps=plan)
            emit(task_id, "agent_started", agent="researcher", step=len(plan) - 1, input=follow_up)
            more = knowledge.search(follow_up)
            emit(task_id, "agent_completed", agent="researcher", step=len(plan) - 1,
                 sources=[{"document_id": h["document_id"], "document": h["document"],
                           "location": h["location"], "score": h["rank"], "excerpt": h["body"][:400]}
                          for h in more])
            store.run("UPDATE tasks SET cursor=? WHERE id=?", (len(plan), task_id))
            if more:
                extra = "\n".join(f'[{h["document"]}, {h["location"]}] {h["body"]}' for h in more)
                draft = model("Revise the answer using this additional evidence. Cite sources as "
                              f"[filename, location]. Goal: {item['goal']}\nDraft:\n{draft}\nNew evidence:\n{extra}")
                emit(task_id, "agent_completed", agent="writer", output=draft, revision=True)
        result = draft if verdict.get("approved") or follow_up else verdict.get("revision", draft)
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
