"""Web tool tests (HTML stripping + fetch/search validation)."""

import pytest

from agentflow.adapters import web


class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._body


def test_strip_html_removes_scripts_and_tags():
    assert web._strip_html("<p>Hello <b>world</b></p><script>bad()</script>") == "Hello world"


def test_fetch_strips_html_and_prefixes_notice():
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(web.urllib.request, "urlopen",
                   lambda *a, **k: _FakeResponse(
                       b"<html><body><h1>T</h1><p>Some content.</p><script>x()</script></body></html>"))
        result = web.fetch("https://example.com")
    assert web.EXTERNAL_WEB_CONTENT_NOTICE in result
    assert "Some content" in result
    assert "x()" not in result


def test_fetch_rejects_non_http_url():
    with pytest.raises(ValueError):
        web.fetch("javascript:alert(1)")


def test_search_validation():
    with pytest.raises(ValueError):
        web.search([])
    with pytest.raises(ValueError):
        web.search(["q"] * 11)


def test_search_formats_sources():
    html_body = b'<a class="result__a" href="https://example.com/a">Title A</a>'
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(web.urllib.request, "urlopen", lambda *a, **k: _FakeResponse(html_body))
        result = web.search(["query"])
    assert "example.com/a" in result
    assert "Cite the relevant URLs" in result
