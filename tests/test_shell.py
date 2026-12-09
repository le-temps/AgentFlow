"""Shell tool tests."""

import pytest

from agentflow.infra import shell


def test_run_echo():
    result = shell.run("echo hello")
    assert result["exit_code"] == 0
    assert "hello" in result["stdout"]


def test_run_rejects_empty_command():
    with pytest.raises(ValueError):
        shell.run("   ")


def test_run_rejects_outside_workdir():
    with pytest.raises(PermissionError):
        shell.run("echo hi", workdir="C:/Windows/System32")


def test_run_rejects_missing_workdir():
    with pytest.raises(ValueError):
        shell.run("echo hi", workdir="nonexistent-subdir")
