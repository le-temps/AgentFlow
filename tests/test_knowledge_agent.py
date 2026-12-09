"""Knowledge sub-agent tests."""

from agentflow.retrieval import knowledge_agent


class _FakeModel:
    def __init__(self, outputs):
        self.outputs = iter(outputs)

    def __call__(self, prompt, **kwargs):
        return next(self.outputs)


def _fake_search(query):
    return [{"id": "d1", "document_id": "d1", "document": "财报.pdf", "location": "page 1",
             "body": "收入 100 元", "rank": 0.5}]


def test_knowledge_agent_full_workflow_approved():
    model = _FakeModel([
        '["检索财报", "写总结"]',
        "收入 100 元 [财报.pdf, page 1]",
        '{"approved": true, "reason": "", "revision": "", "follow_up_query": ""}',
    ])
    result = knowledge_agent.run("总结财报", model, _fake_search)
    assert "收入 100 元" in result
    assert "财报.pdf" in result


def test_knowledge_agent_followup_revises():
    model = _FakeModel([
        '["检索财报"]',
        "第一版",
        '{"approved": false, "reason": "证据不足", "revision": "修订版", "follow_up_query": "补充细节"}',
        "修订后的版本",
    ])
    result = knowledge_agent.run("总结财报", model, _fake_search)
    assert result == "修订后的版本"


def test_knowledge_agent_reviewer_failure_returns_draft():
    model = _FakeModel([
        '["检索财报"]',
        "收入 100 元 [财报.pdf, page 1]",
        "not json",  # reviewer fails to parse
    ])
    result = knowledge_agent.run("总结财报", model, _fake_search)
    assert "收入 100 元" in result
