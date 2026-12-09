"""Skill discovery keeps full instructions behind an exact-name tool lookup."""

import tempfile
import unittest
from pathlib import Path

from agentflow.infra import skill_catalog


class SkillCatalogTest(unittest.TestCase):
    def test_workspace_skill_overrides_shared_skill_and_falls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            shared = base / "shared"
            workspace = base / "workspace"
            local = workspace / ".agents" / "skills"
            for root, name, body in ((shared, "method", "Shared method"),
                                     (shared, "shared-only", "Shared only"),
                                     (local, "method", "Local method")):
                skill_dir = root / name
                skill_dir.mkdir(parents=True, exist_ok=True)
                (skill_dir / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: {body}\n---\n\n{body}\n",
                    encoding="utf-8")
            original = skill_catalog.ROOT
            try:
                skill_catalog.ROOT = shared
                skills = skill_catalog.discover_for_workspace(workspace)
                self.assertEqual([skill.name for skill in skills], ["method", "shared-only"])
                self.assertIn("Local method", skill_catalog.read_for_workspace(
                    "method", workspace)["instructions"])
                self.assertIn("Shared only", skill_catalog.read_for_workspace(
                    "shared-only", workspace)["instructions"])
            finally:
                skill_catalog.ROOT = original

    def test_catalog_exposes_summary_then_loads_instructions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "example-skill"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(
                "---\nname: example-skill\ndescription: Use an example tool.\n---\n\nDo the work.\n",
                encoding="utf-8")
            skills = skill_catalog.discover(root)
            self.assertEqual([skill.name for skill in skills], ["example-skill"])
            self.assertNotIn("Do the work", skill_catalog.prompt_catalog(skills))
            self.assertIn("Do the work", skill_catalog.read("example-skill", root)["instructions"])
            with self.assertRaises(ValueError):
                skill_catalog.read("../example-skill", root)

    def test_catalog_parses_when_to_use(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill_dir = root / "doc-skill"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(
                "---\nname: doc-skill\ndescription: Read docs.\nwhenToUse: 当需要查文档时使用\n---\n\nBody.\n",
                encoding="utf-8")
            skills = skill_catalog.discover(root)
            self.assertEqual(skills[0].when_to_use, "当需要查文档时使用")
            self.assertIn("当需要查文档时使用", skill_catalog.prompt_catalog(skills))
            self.assertEqual(skill_catalog.read("doc-skill", root)["when_to_use"],
                             "当需要查文档时使用")


if __name__ == "__main__":
    unittest.main()
