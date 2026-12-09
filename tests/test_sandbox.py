"""Sandbox path confinement tests."""

import pytest

from agentflow.infra import sandbox


def test_resolve_workspace_path_relative():
    assert sandbox.resolve_workspace_path("backend") == sandbox.WORKSPACE / "backend"


def test_resolve_workspace_path_rejects_outside():
    with pytest.raises(PermissionError):
        sandbox.resolve_workspace_path("C:/Windows/System32")


def test_is_within_workspace():
    assert sandbox.is_within_workspace("backend")
    assert not sandbox.is_within_workspace("C:/Windows")
