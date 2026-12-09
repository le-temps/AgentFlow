"""Filesystem tool tests."""

from agentflow.infra import fs


def test_list_dir(tmp_path):
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    names = {entry["name"] for entry in fs.list_dir(str(tmp_path))}
    assert names == {"a.txt", "sub"}


def test_grep_finds_matching_line(tmp_path):
    (tmp_path / "f.txt").write_text("hello world\nfoo bar\n", encoding="utf-8")
    hits = fs.grep("world", str(tmp_path))
    assert len(hits) == 1
    assert hits[0]["line"] == 1
    assert "hello world" in hits[0]["text"]


def test_glob_workspace_matches_python_files():
    matches = fs.glob("backend/**/*.py")
    assert any(match.endswith("store.py") for match in matches)
