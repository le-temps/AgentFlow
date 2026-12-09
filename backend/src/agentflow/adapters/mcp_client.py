"""MCP client: expose external MCP servers' tools as AgentFlow tools.

Ported from DSH `mcp-client`, reduced to the stdio and streamable-HTTP transports
plus `tools/list` and `tools/call`, with per-server tool allow/deny wildcard
filters. Servers are configured through `AGENTFLOW_MCP_SERVERS` (a JSON array of
`{name, command?, args?, url?, allow?, deny?}`); each call connects once, so the
connection is stateless and safe across turns.
"""

import asyncio
import json
import os
import re
from functools import lru_cache

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client


def _servers_from_env():
    """Parse AGENTFLOW_MCP_SERVERS into [{name, command?, args?, url?, allow?, deny?}]."""
    raw = os.getenv("AGENTFLOW_MCP_SERVERS", "").strip()
    if not raw:
        return []
    result = []
    for server in json.loads(raw):
        name = str(server.get("name", ""))
        if not name:
            continue
        entry = {"name": name}
        if server.get("url"):
            entry["url"] = str(server["url"])
        elif server.get("command"):
            entry["command"] = str(server["command"])
            entry["args"] = [str(arg) for arg in server.get("args", [])]
        else:
            continue  # needs a url or a command
        if "allow" in server:
            entry["allow"] = [str(pattern) for pattern in server["allow"]]
        if "deny" in server:
            entry["deny"] = [str(pattern) for pattern in server["deny"]]
        result.append(entry)
    return result


def _matches(patterns, name: str) -> bool:
    """Whether a tool name matches any `*`-wildcard pattern."""
    for pattern in patterns:
        regex = re.escape(pattern).replace(r"\*", ".*")
        if re.fullmatch(regex, name):
            return True
    return False


def _allowed(server: dict, name: str) -> bool:
    allow = server.get("allow")
    deny = server.get("deny")
    if allow and not _matches(allow, name):
        return False
    if deny and _matches(deny, name):
        return False
    return True


def _connect(server: dict):
    """Return the async context manager for a server's configured transport."""
    if "url" in server:
        return streamable_http_client(server["url"])
    params = StdioServerParameters(command=server["command"], args=server.get("args", []))
    return stdio_client(params)


async def _list_tools_async(server: dict):
    async with _connect(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.list_tools()
            return [(tool.name, tool.description or "", tool.input_schema or {})
                    for tool in result.tools if _allowed(server, tool.name)]


async def _call_tool_async(server: dict, name: str, arguments: dict):
    async with _connect(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(name, arguments)
            texts = [item.text for item in result.content if hasattr(item, "text")]
            images = [{"mimeType": getattr(item, "mimeType", "image/png"),
                       "bytes": len(getattr(item, "data", "") or "")}
                      for item in result.content
                      if getattr(item, "type", None) == "image"]
            payload = {"text": "\n".join(texts),
                       "isError": bool(getattr(result, "is_error", False))}
            if images:
                # Image content (e.g. screenshots) is reported, not base64-dumped:
                # the text-only model gateway can't see pixels; it can use the
                # text-based get_window_state/list_apps tools instead.
                payload["images"] = images
            return payload


def _call_tool(server, name, arguments):
    return asyncio.run(_call_tool_async(server, name, arguments))


@lru_cache(maxsize=1)
def load_tools():
    """Return (tool_name, description, parameters, server, remote_name) for every MCP tool.

    Unavailable servers are skipped with a warning rather than failing the whole registry.
    """
    tools = []
    for server in _servers_from_env():
        try:
            entries = asyncio.run(_list_tools_async(server))
        except Exception as exc:  # noqa: BLE001
            print(f"[mcp_client] skip server {server['name']}: {exc}")
            continue
        for name, description, schema in entries:
            tool_name = f"mcp_{server['name']}_{name}"
            tools.append((tool_name, description, schema, server, name))
    return tools
