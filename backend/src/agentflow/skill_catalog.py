"""Workspace skill catalog: summaries in the prompt, instructions on demand."""

import re
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3] / ".agents" / "skills"
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path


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
        name = re.search(r"(?m)^name:\s*(.+?)\s*$", fields)
        description = re.search(r"(?m)^description:\s*(.+?)\s*$", fields)
        if name and description and name.group(1).strip() == directory.name:
            skills.append(Skill(directory.name, description.group(1).strip()[:500], path))
    return sorted(skills, key=lambda skill: skill.name)


def read(name: str, root: Path = ROOT) -> dict:
    if not NAME.fullmatch(name):
        raise ValueError("Invalid skill name")
    skill = next((item for item in discover(root) if item.name == name), None)
    if skill is None:
        raise ValueError(f"Unknown skill: {name}")
    return {"name": skill.name, "description": skill.description,
            "instructions": skill.path.read_text(encoding="utf-8"),
            "resource_base": str(skill.path.parent)}


def prompt_catalog(skills: list[Skill]) -> str:
    if not skills:
        return ""
    entries = "\n".join(f"- {skill.name}: {skill.description}" for skill in skills)
    return ("\nAvailable skills (summaries only):\n" + entries +
            "\nIf a skill is relevant or named by the user, call read_skill for its instructions. "
            "Do not infer instructions from its summary.")
