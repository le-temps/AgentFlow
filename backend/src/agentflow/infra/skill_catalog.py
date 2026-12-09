"""Workspace skill catalog: summaries in the prompt, instructions on demand."""

import re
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
