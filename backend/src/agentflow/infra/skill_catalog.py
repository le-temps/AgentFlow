"""Workspace skill catalog: summaries in the prompt, instructions on demand."""

import re
import shutil
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4] / ".agents" / "skills"
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path
    when_to_use: str = ""


def _field(fields: str, key: str) -> str:
    """Extract one scalar frontmatter field (camelCase or snake_case)."""
    match = re.search(rf"(?m)^{key}:\s*(.+?)\s*$", fields)
    return match.group(1).strip() if match else ""


def discover(root: Path = ROOT) -> list[Skill]:
    if not root.is_dir():
        return []
    skills = []
    root_path = root.resolve()
    for directory in root.iterdir():
        if not directory.is_dir() or not NAME.fullmatch(directory.name):
            continue
        path = directory / "SKILL.md"
        if not path.resolve().is_relative_to(root_path) or not path.is_file() or path.stat().st_size > 65536:
            continue
        head = path.read_text(encoding="utf-8")[:8192]
        if not head.startswith("---\n"):
            continue
        parts = head.split("---", 2)
        if len(parts) < 3:
            continue
        fields = parts[1]
        name = _field(fields, "name")
        description = _field(fields, "description")
        when_to_use = _field(fields, "whenToUse") or _field(fields, "when_to_use")
        if name and description and name == directory.name:
            skills.append(Skill(directory.name, description[:500], path, when_to_use[:500]))
    return sorted(skills, key=lambda skill: skill.name)


def read(name: str, root: Path = ROOT) -> dict:
    if not NAME.fullmatch(name):
        raise ValueError("Invalid skill name")
    skill = next((item for item in discover(root) if item.name == name), None)
    if skill is None:
        raise ValueError(f"Unknown skill: {name}")
    return {"name": skill.name, "description": skill.description,
            "when_to_use": skill.when_to_use,
            "instructions": skill.path.read_text(encoding="utf-8"),
            "resource_base": str(skill.path.parent)}


def discover_for_workspace(workspace_root: Path) -> list[Skill]:
    """Merge shared skills with the selected workspace's skills; local names win."""
    shared = {skill.name: skill for skill in discover(ROOT)}
    local_root = workspace_root.resolve() / ".agents" / "skills"
    for skill in discover(local_root):
        shared[skill.name] = skill
    return sorted(shared.values(), key=lambda skill: skill.name)


def read_for_workspace(name: str, workspace_root: Path) -> dict:
    skill = next((item for item in discover_for_workspace(workspace_root)
                  if item.name == name), None)
    if skill is None:
        raise ValueError(f"Unknown skill: {name}")
    return {"name": skill.name, "description": skill.description,
            "when_to_use": skill.when_to_use,
            "instructions": skill.path.read_text(encoding="utf-8"),
            "resource_base": str(skill.path.parent)}


def prompt_catalog(skills: list[Skill]) -> str:
    if not skills:
        return ""
    entries = "\n".join(
        f"- {skill.name}: {skill.description}"
        + (f"（适用：{skill.when_to_use}）" if skill.when_to_use else "")
        for skill in skills)
    return ("\nAvailable skills (summaries only):\n" + entries +
            "\nIf a skill is relevant or named by the user, call read_skill for its instructions. "
            "Do not infer instructions from its summary.")


# ---------------------------------------------------------------- write side
def _skills_dir(workspace_root: Path | None) -> Path:
    """Workspace-local skills directory (user-authored/evolved skills land here)."""
    return (workspace_root or Path(ROOT).parent.parent).resolve() / ".agents" / "skills"


def _drafts_dir(workspace_root: Path | None) -> Path:
    """Isolated draft area; drafts here are inert and never discovered."""
    return (workspace_root or Path(ROOT).parent.parent).resolve() / ".agents" / "skill-drafts"


def _check_skill(name, description, when_to_use, instructions):
    if not NAME.fullmatch(name):
        raise ValueError(f"invalid skill name: {name}")
    if not (description or "").strip():
        raise ValueError("description is required")
    if len(description or "") > 500:
        raise ValueError("description too long (max 500)")
    if len(when_to_use or "") > 500:
        raise ValueError("when_to_use too long (max 500)")
    if not (instructions or "").strip():
        raise ValueError("instructions are required")


def write_draft(name, description, when_to_use="", instructions="",
                source="user", sources=None, workspace_root=None) -> dict:
    """Write a skill draft to the isolated draft area (inert, not discoverable)."""
    _check_skill(name, description, when_to_use, instructions)
    lines = ["---",
             f"name: {name}",
             f"description: {description.strip()}",
             f"when_to_use: {(when_to_use or '').strip()}",
             f"source: {source}",
             "version: 1"]
    if sources:
        lines.append("sources: " + " , ".join(str(s) for s in sources))
    lines.append("---")
    text = "\n".join(lines) + "\n" + instructions.strip() + "\n"
    if len(text.encode("utf-8")) > 65536:
        raise ValueError("instructions too large (max 64 KiB total)")
    drafts = _drafts_dir(workspace_root)
    drafts.mkdir(parents=True, exist_ok=True)
    path = drafts / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    return {"name": name, "status": "draft", "path": str(path)}


def list_drafts(workspace_root=None) -> list[dict]:
    drafts = _drafts_dir(workspace_root)
    if not drafts.is_dir():
        return []
    out = []
    for path in sorted(drafts.glob("*.md")):
        head = path.read_text(encoding="utf-8")[:8192]
        if not head.startswith("---\n"):
            continue
        parts = head.split("---", 2)
        if len(parts) < 3:
            continue
        fields = parts[1]
        out.append({"name": path.stem,
                    "description": _field(fields, "description")[:500],
                    "when_to_use": _field(fields, "whenToUse") or _field(fields, "when_to_use")})
    return sorted(out, key=lambda d: d["name"])


def read_draft(name, workspace_root=None) -> dict:
    if not NAME.fullmatch(name):
        raise ValueError("invalid skill name")
    path = _drafts_dir(workspace_root) / f"{name}.md"
    if not path.is_file():
        raise ValueError(f"no draft named: {name}")
    return {"name": name, "instructions": path.read_text(encoding="utf-8"),
            "path": str(path)}


def activate(name, workspace_root=None) -> dict:
    """Promote a draft into the active skill set (add-only; never overwrites)."""
    if not NAME.fullmatch(name):
        raise ValueError("invalid skill name")
    root = (workspace_root or Path(ROOT).parent.parent).resolve()
    src = _drafts_dir(workspace_root) / f"{name}.md"
    if not src.is_file():
        raise ValueError(f"no draft named: {name}")
    if any(s.name == name for s in discover_for_workspace(root)):
        raise ValueError(f"skill already exists: {name}")
    dest = _skills_dir(workspace_root) / name
    dest.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest / "SKILL.md"))
    return {"name": name, "status": "active", "path": str(dest / "SKILL.md")}


def discard_draft(name, workspace_root=None) -> dict:
    if not NAME.fullmatch(name):
        raise ValueError("invalid skill name")
    path = _drafts_dir(workspace_root) / f"{name}.md"
    if not path.is_file():
        raise ValueError(f"no draft named: {name}")
    path.unlink()
    return {"name": name, "status": "discarded"}


def delete_skill(name, workspace_root=None) -> dict:
    """Archive an active workspace skill (moved out of the discoverable set)."""
    if not NAME.fullmatch(name):
        raise ValueError("invalid skill name")
    src = _skills_dir(workspace_root) / name
    if not src.is_dir():
        raise ValueError(f"no skill named: {name}")
    trash = _skills_dir(workspace_root).parent / "skill-trash"
    trash.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(trash / name))
    return {"name": name, "status": "archived"}
