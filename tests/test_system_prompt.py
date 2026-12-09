"""System-prompt assembly tests."""

from agentflow.runtime import system_prompt


def test_render_prompt_sorts_drops_empty_and_joins():
    sections = [
        system_prompt.PromptSection("later", 500, "上下文"),
        system_prompt.PromptSection("identity", -1000, "身份"),
        system_prompt.PromptSection("empty", 0, "   "),
    ]
    assert system_prompt.render_prompt(sections) == "身份\n\n上下文"


def test_render_prompt_orders_same_order_by_name():
    sections = [
        system_prompt.PromptSection("b", 10, "B"),
        system_prompt.PromptSection("a", 10, "A"),
    ]
    assert system_prompt.render_prompt(sections) == "A\n\nB"


def test_order_tools_sorts_by_name():
    schemas = [
        {"name": "zeta", "description": "", "parameters": {}},
        {"name": "alpha", "description": "", "parameters": {}},
    ]
    assert [schema["name"] for schema in system_prompt.order_tools(schemas)] == ["alpha", "zeta"]
