"""外部进程（飞书 bot）新建对话时，桌面端应能通过全局事件流感知并弹开。"""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from agentflow import engine
from agentflow.app import app
from agentflow.persistence import store


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", Path(tmp_path) / "notify.sqlite3")
    store.init()
    # 避免 create() 真的启动 agent 线程
    monkeypatch.setattr(engine, "launch", lambda task_id: None)
    return TestClient(app)


def test_create_records_origin_in_task_created(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    tid = engine.create("飞书来的问题", mode="agent", origin="feishu")
    row = store.one("SELECT kind,payload FROM events WHERE task_id=? AND kind='task_created'", (tid,))
    assert row is not None
    assert json.loads(row["payload"])["origin"] == "feishu"


def test_create_defaults_origin_empty(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    tid = engine.create("桌面端本地问题")
    row = store.one("SELECT payload FROM events WHERE task_id=? AND kind='task_created'", (tid,))
    assert json.loads(row["payload"]).get("origin", "") == ""


def test_global_stream_only_pushes_task_created_after_cursor(tmp_path, monkeypatch):
    client = _setup(tmp_path, monkeypatch)
    tid = engine.create("飞书弹窗测试", mode="agent", origin="feishu")
    # 再写一条非 task_created 事件，验证被过滤
    store.event(tid, "turn_started", {"n": 1})

    with client.stream("GET", "/api/events/stream", params={"after": 0}) as response:
        assert response.status_code == 200
        pushed = []
        for line in response.iter_lines():
            if line.startswith("data: "):
                pushed.append(json.loads(line[6:]))
                break  # 流持续推送，读一条即可
    # 首条必为 task_created（turn_started 被过滤），且带飞书来源
    assert pushed and pushed[0]["kind"] == "task_created"
    assert json.loads(pushed[0]["payload"]).get("origin") == "feishu"
