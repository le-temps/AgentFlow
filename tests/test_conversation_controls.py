"""Conversation question and deletion endpoints."""

from fastapi.testclient import TestClient

from agentflow.app import app
from agentflow.persistence import store


def test_pending_questions_and_delete_conversation(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "controls.sqlite3")
    store.init()
    task_id = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status) VALUES(?,?,'completed')", (task_id, "测试对话"))
    store.run("INSERT INTO messages(id,task_id,role,body) VALUES(?,?,'user','你好')",
              (store.new_id(), task_id))
    question_id = store.request_user_questions(task_id, [{"id": "q1", "question": "怎么继续？"}])
    client = TestClient(app)

    pending = client.get(f"/api/tasks/{task_id}/questions")
    assert pending.status_code == 200
    assert pending.json()["id"] == question_id
    assert client.post(f"/api/tasks/{task_id}/answer-questions", json={
        "question_id": question_id, "answers": [{"id": "q1", "selected": [], "custom": "按方案二"}],
    }).status_code == 200
    assert client.get(f"/api/tasks/{task_id}/questions").json() is None

    assert client.delete(f"/api/tasks/{task_id}").status_code == 200
    assert store.one("SELECT id FROM tasks WHERE id=?", (task_id,)) is None
    assert store.one("SELECT id FROM messages WHERE task_id=?", (task_id,)) is None
    assert store.one("SELECT id FROM user_questions WHERE task_id=?", (task_id,)) is None


def test_running_conversation_cannot_be_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "running.sqlite3")
    store.init()
    task_id = store.new_id()
    store.run("INSERT INTO tasks(id,goal,status) VALUES(?,?,'running')", (task_id, "运行中"))
    response = TestClient(app).delete(f"/api/tasks/{task_id}")
    assert response.status_code == 409
    assert store.one("SELECT id FROM tasks WHERE id=?", (task_id,)) is not None
