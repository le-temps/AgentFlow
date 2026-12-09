"""CJK-aware token estimation tests."""

from agentflow.runtime import token_meter


def test_cjk_counts_one_token_per_character():
    assert token_meter.estimate_tokens("中文") == 2
    assert token_meter.estimate_tokens("你好世界") == 4


def test_ascii_four_chars_per_token():
    assert token_meter.estimate_tokens("abcd") == 1
    assert token_meter.estimate_tokens("abcdefgh") == 2


def test_mixed_script():
    # "中" (1 CJK) + " abc" (4 non-CJK chars -> 1 token) = 2
    assert token_meter.estimate_tokens("中 abc") == 2


def test_empty_text_is_zero():
    assert token_meter.estimate_tokens("") == 0


def test_message_adds_overhead():
    msg = {"role": "user", "body": "中文"}
    assert token_meter.estimate_message_tokens(msg) == 4 + 2


def test_message_accepts_content_key():
    msg = {"role": "assistant", "content": "abcd"}
    assert token_meter.estimate_message_tokens(msg) == 4 + 1


def test_history_sums_messages():
    total = token_meter.estimate_history_tokens([
        {"role": "user", "body": "中"},
        {"role": "assistant", "body": "ab"},
    ])
    assert total == (4 + 1) + (4 + 1)
