"""Skill discovery keeps full instructions behind an exact-name tool lookup."""

import tempfile
import unittest
from pathlib import Path

from agentflow import skill_catalog


class SkillCatalogTest(unittest.TestCase):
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
