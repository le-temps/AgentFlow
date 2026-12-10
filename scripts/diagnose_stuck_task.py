# -*- coding: utf-8 -*-
"""Dump workspaces + the beamqa workspace's recent task event trace to a UTF-8 file."""
import sqlite3
import json
from pathlib import Path

DB = Path("data/agentflow.sqlite3")
OUT = Path("scripts/task_trace.txt")

con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=3)
con.row_factory = sqlite3.Row
lines = []

def emit(s=""):
    lines.append(s)

emit(f"DB: {DB}")

# workspaces
emit("\n=== workspaces ===")
for w in con.execute("SELECT id, name, path FROM workspaces ORDER BY name").fetchall():
    emit(f"  id={w['id'][:8]} name={w['name']} path={w['path']}")

# find beamqa workspace
ws = con.execute("SELECT id, name, path FROM workspaces WHERE name LIKE '%beamqa%' OR path LIKE '%beamqa%'").fetchall()
emit(f"\n=== beamqa 工作区 ===")
for w in ws:
    emit(f"  id={w['id']} name={w['name']} path={w['path']}")

# recent tasks in beamqa workspace(s)
emit("\n=== beamqa 最近任务 ===")
ws_ids = [w["id"] for w in ws]
if ws_ids:
    marks = ",".join("?" for _ in ws_ids)
    for t in con.execute(
        f"SELECT id, goal, status, mode, route, created_at FROM tasks "
        f"WHERE workspace_id IN ({marks}) ORDER BY created_at DESC LIMIT 6", ws_ids
    ).fetchall():
        emit(f"  [{t['created_at']}] id={t['id'][:8]} status={t['status']} mode={t['mode']} "
             f"route={t['route']} goal={t['goal']!r}")

    # full event trace of the most recent beamqa task
    latest = con.execute(
        f"SELECT id, goal, status, result FROM tasks WHERE workspace_id IN ({marks}) "
        f"ORDER BY created_at DESC LIMIT 1", ws_ids
    ).fetchone()
    if latest:
        emit(f"\n=== 最新任务 {latest['id'][:8]} 完整事件 ===")
        emit(f"  goal={latest['goal']!r}")
        emit(f"  status={latest['status']}")
        emit(f"  result={ (latest['result'] or '')[:500]!r}")
        evs = con.execute(
            "SELECT kind, payload, created_at FROM events WHERE task_id=? ORDER BY id", (latest["id"],)
        ).fetchall()
        for e in evs:
            payload = (e["payload"] or "").replace("\n", " ")
            emit(f"  {e['created_at']}  {e['kind']:22} {payload[:400]}")
        emit(f"  (共 {len(evs)} 条事件)")
else:
    emit("  未找到 beamqa 工作区（可能在别的 DB）")

con.close()
OUT.write_text("\n".join(lines), encoding="utf-8")
print(f"wrote {OUT} ({len(lines)} lines)")
