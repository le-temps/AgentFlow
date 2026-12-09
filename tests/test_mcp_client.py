"""MCP client tests (config parsing + empty/skip behavior)."""

import os
from unittest.mock import patch

from agentflow.adapters import mcp_client


def test_servers_from_env_empty():
    with patch.dict(os.environ, {}, clear=True):
        assert mcp_client._servers_from_env() == []


def test_servers_from_env_parses_json():
    with patch.dict(os.environ, {
        "AGENTFLOW_MCP_SERVERS": '[{"name":"srv","command":"python","args":["-m","x"]}]',
    }):
        assert mcp_client._servers_from_env() == [
            {"name": "srv", "command": "python", "args": ["-m", "x"]}]


def test_load_tools_empty_without_servers():
    mcp_client.load_tools.cache_clear()
    with patch.dict(os.environ, {}, clear=True):
        assert mcp_client.load_tools() == []


def test_load_tools_skips_unavailable_server():
    mcp_client.load_tools.cache_clear()
    with patch.dict(os.environ, {
        "AGENTFLOW_MCP_SERVERS": '[{"name":"bad","command":"nonexistent-cmd-xyz","args":[]}]',
    }):
        assert mcp_client.load_tools() == []


def test_servers_from_env_parses_url_and_filters():
    with patch.dict(os.environ, {
        "AGENTFLOW_MCP_SERVERS": (
            '[{"name":"remote","url":"https://mcp.example.com/mcp","allow":["search_*"],"deny":["search_secret"]}]'),
    }):
        servers = mcp_client._servers_from_env()
        assert servers == [{
            "name": "remote", "url": "https://mcp.example.com/mcp",
            "allow": ["search_*"], "deny": ["search_secret"],
        }]


def test_allowed_wildcard_filter():
    server = {"allow": ["search_*"], "deny": ["search_secret"]}
    assert mcp_client._allowed(server, "search_docs")
    assert not mcp_client._allowed(server, "search_secret")
    assert not mcp_client._allowed(server, "other_tool")


def test_matches_wildcard():
    assert mcp_client._matches(["mcp_*"], "mcp_server")
    assert mcp_client._matches(["*_tool"], "my_tool")
    assert not mcp_client._matches(["mcp_*"], "other")
