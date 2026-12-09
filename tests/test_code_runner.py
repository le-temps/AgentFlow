"""Code-as-action execution tests."""

import pytest

from agentflow.runtime import code_runner


def test_run_expression_value():
    assert code_runner.run("2 + 3")["result"] == "5"


def test_run_statements_capture_stdout():
    result = code_runner.run("print('hello')\nprint('world')")
    assert "hello" in result["stdout"]
    assert "world" in result["stdout"]


def test_run_uses_safe_modules():
    assert code_runner.run("math.sqrt(16)")["result"] == "4.0"


def test_run_blocks_dangerous_import():
    with pytest.raises((ImportError, NameError, AttributeError, SyntaxError)):
        code_runner.run("import os; os.system('echo hi')")


def test_run_blocks_file_open():
    with pytest.raises(NameError):
        code_runner.run("open('/etc/passwd')")


def test_run_rejects_empty_code():
    with pytest.raises(ValueError):
        code_runner.run("   ")
