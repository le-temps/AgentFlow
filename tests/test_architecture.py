# -*- coding: utf-8 -*-
"""Enforce the capability-package import direction (structure-codebase M5).

Rules enforced here:
  * core subpackages (runtime/workflow/retrieval/memory/delegation/
    scheduling/collaboration) must not import `adapters`.
  * `persistence` is a leaf: it imports no agentflow module.
"""

import ast
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "backend" / "src" / "agentflow"

CORE = {"runtime", "workflow", "retrieval", "memory", "delegation",
        "scheduling", "collaboration"}


def subpackage_of(path: Path) -> str:
    parts = path.relative_to(SRC).parts
    return parts[0] if len(parts) > 1 else ""


def agentflow_imports(path: Path) -> set:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("agentflow"):
            if node.module == "agentflow":
                mods.update(a.name for a in node.names)
            else:
                mods.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("agentflow."):
                    mods.add(a.name.split(".")[1])
    return mods


class ArchitectureTest(unittest.TestCase):
    def test_core_does_not_import_adapters(self):
        for p in SRC.rglob("*.py"):
            if "__init__" in p.name:
                continue
            if subpackage_of(p) in CORE:
                self.assertNotIn("adapters", agentflow_imports(p),
                                 f"{p.relative_to(SRC)} (core) imports adapters")

    def test_persistence_is_leaf(self):
        for p in (SRC / "persistence").rglob("*.py"):
            if "__init__" in p.name:
                continue
            self.assertEqual(agentflow_imports(p), set(),
                             f"{p.relative_to(SRC)} imports agentflow modules")

    def test_adapters_do_not_import_core(self):
        for p in (SRC / "adapters").rglob("*.py"):
            if "__init__" in p.name:
                continue
            imports = agentflow_imports(p)
            for core in CORE:
                self.assertNotIn(core, imports,
                                 f"{p.relative_to(SRC)} imports core '{core}'")


if __name__ == "__main__":
    unittest.main()
