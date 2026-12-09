"""Content-addressed attachment dedup tests."""

import tempfile
from pathlib import Path

from agentflow.infra import workspace

from agentflow.persistence import store

from agentflow.retrieval import knowledge


def test_add_document_dedups_only_identical_uploads():
    temp = tempfile.TemporaryDirectory()
    old = store.DB_PATH
    store.DB_PATH = Path(temp.name) / "docs.sqlite3"
    try:
        store.init()
        first = knowledge.add_document(None, "a.txt", "相同的正文内容".encode("utf-8"))
        again = knowledge.add_document(None, "a.txt", "相同的正文内容".encode("utf-8"))
        other = knowledge.add_document(None, "b.txt", "相同的正文内容".encode("utf-8"))
        assert first == again   # identical content AND name -> same identity
        assert other != first   # same content, different name -> distinct identity
        assert len(store.rows("SELECT id FROM documents")) == 2
    finally:
        store.DB_PATH = old
        temp.cleanup()


def test_workspace_info_lists_root_entries():
    info = workspace.info()
    assert info["root"] == str(workspace.ROOT)
    assert any(entry["name"] == "backend" for entry in info["entries"])
    assert all(entry["type"] in {"file", "dir"} for entry in info["entries"])
