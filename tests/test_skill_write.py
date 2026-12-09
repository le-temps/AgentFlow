# -*- coding: utf-8 -*-
"""Skill write-side tests: drafts are inert until activated (E1 safety gate)."""

import shutil
import tempfile
from pathlib import Path

import pytest

from agentflow.infra import skill_catalog


def _ws():
    return Path(tempfile.mkdtemp())


def test_draft_not_discoverable_until_activated():
    ws = _ws()
    try:
        skill_catalog.write_draft("demo-skill", "演示", "需要时", "正文指令",
                                  workspace_root=ws)
        # E1: a draft must not enter the discoverable skill set
        names = {s.name for s in skill_catalog.discover_for_workspace(ws)}
        assert "demo-skill" not in names
        # after activation it becomes discoverable
        skill_catalog.activate("demo-skill", workspace_root=ws)
        names = {s.name for s in skill_catalog.discover_for_workspace(ws)}
        assert "demo-skill" in names
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def test_activate_is_add_only_never_overwrites():
    ws = _ws()
    try:
        skill_catalog.write_draft("dup", "desc", "", "body-one", workspace_root=ws)
        skill_catalog.activate("dup", workspace_root=ws)
        # a second draft with the same name must not overwrite the active skill
        skill_catalog.write_draft("dup", "desc2", "", "body-two", workspace_root=ws)
        with pytest.raises(ValueError):
            skill_catalog.activate("dup", workspace_root=ws)
        active = skill_catalog.read_for_workspace("dup", ws)["instructions"]
        assert "body-one" in active
        assert "body-two" not in active
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def test_delete_skill_removes_from_discovery():
    ws = _ws()
    try:
        skill_catalog.write_draft("gone", "desc", "", "body", workspace_root=ws)
        skill_catalog.activate("gone", workspace_root=ws)
        assert "gone" in {s.name for s in skill_catalog.discover_for_workspace(ws)}
        skill_catalog.delete_skill("gone", workspace_root=ws)
        assert "gone" not in {s.name for s in skill_catalog.discover_for_workspace(ws)}
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def test_discard_draft_removes_it():
    ws = _ws()
    try:
        skill_catalog.write_draft("temp", "desc", "", "body", workspace_root=ws)
        assert skill_catalog.list_drafts(ws)
        skill_catalog.discard_draft("temp", workspace_root=ws)
        assert not skill_catalog.list_drafts(ws)
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def test_write_draft_validates():
    ws = _ws()
    try:
        with pytest.raises(ValueError):
            skill_catalog.write_draft("Bad Name", "desc", "", "body", workspace_root=ws)
        with pytest.raises(ValueError):
            skill_catalog.write_draft("ok", "", "", "body", workspace_root=ws)
        with pytest.raises(ValueError):
            skill_catalog.write_draft("ok", "desc", "", "", workspace_root=ws)
    finally:
        shutil.rmtree(ws, ignore_errors=True)
