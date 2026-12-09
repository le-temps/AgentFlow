"""Workspace entity (DSH `workspace` package, reduced)."""

import os
from pathlib import Path

from agentflow.persistence import store

ROOT = Path(__file__).resolve().parents[4]


def list_workspaces() -> list[dict]:
    return store.rows("SELECT id,name,path,created_at FROM workspaces ORDER BY created_at,id")


def create(name: str, path: str) -> dict:
    title = name.strip()
    if not title:
        raise ValueError("workspace name is required")
    if len(title) > 80:
        raise ValueError("workspace name is too long")
    if store.one("SELECT id FROM workspaces WHERE name=?", (title,)):
        raise ValueError("workspace name already exists")
    folder = Path(path.strip())
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError("workspace path must be an existing absolute directory")
    resolved = folder.resolve()
    for existing in list_workspaces():
        if existing["path"] and os.path.normcase(existing["path"]) == os.path.normcase(str(resolved)):
            raise ValueError("directory is already a workspace")
    workspace_id = store.new_id()
    store.run("INSERT INTO workspaces(id,name,path) VALUES(?,?,?)", (workspace_id, title,
                                                                  str(resolved)))
    return store.one("SELECT id,name,path,created_at FROM workspaces WHERE id=?", (workspace_id,))


def path_for(workspace_id: str) -> Path:
    row = store.one("SELECT path FROM workspaces WHERE id=?", (workspace_id,))
    if not row:
        raise ValueError(f"Unknown workspace: {workspace_id}")
    return Path(row["path"] or ROOT)


def info(root: Path | None = None) -> dict:
    """Return the workspace root and its top-level entries."""
    entries = []
    selected = root or ROOT
    for path in sorted(selected.iterdir()):
        entries.append({"name": path.name, "type": "dir" if path.is_dir() else "file"})
    return {"root": str(selected), "entries": entries}
