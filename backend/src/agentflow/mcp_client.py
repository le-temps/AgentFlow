"""MCP client: expose external MCP servers' tools as AgentFlow tools (P2-1).

Ported from DSH `mcp-client`, reduced to the stdio transport plus `tools/list` and
`tools/call`. Servers are configured through the `AGENTFLOW_MCP_SERVERS` env var
(a JSON array of `{name, command, args}`); each call connects once, so the
connection is stateless and safe across turns.
"""

import asyncio
import json
import os
from functools import lru_cache

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _servers_from_env():
    """Parse AGENTFLOW_MCP_SERVERS into [{name, command, args}]."""
    raw = os.getenv("AGENTFLOW_MCP_SERVERS", "").strip()
    if not raw:
        return []
    servers = json.loads(raw)
    return [{"name": str(server["name"]), "command": str(server["command"]),
             "args": [str(arg) for arg in server.get("args", [])]}
            for server in servers if server.get("name") and server.get("command")]


async def _list_tools_async(server):
    params = StdioServerParameters(command=server["command"], args=server["args"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.list_tools()
            return [(tool.name, tool.description or "", tool.inputSchema or {})
                    for tool in result.tools]


async def _call_tool_async(server, name, arguments):
    params = StdioServerParameters(command=server["command"], args=server["args"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(name, arguments)
            texts = [item.text for item in result.content if hasattr(item, "text")]
            return {"text": "\n".join(texts),
                    "isError": bool(getattr(result, "isError", False))}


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
