"""AgentFlow knowledge MCP server: python -m agentflow.mcp_server."""

import os
from pathlib import Path

from mcp.server import MCPServer

from agentflow import knowledge, store

mcp = MCPServer("AgentFlow Knowledge")


@mcp.tool()
def search_documents(query: str, limit: int = 5) -> list[dict]:
    """Search authorized local documents and return source, location and relevance rank."""
    store.init()
    return knowledge.search(query, max(1, min(limit, 20)))


if __name__ == "__main__":
    if not os.getenv("AGENTFLOW_DATA_DIR"):
        store.DB_PATH = Path(__file__).resolve().parents[3] / "data" / "agentflow.sqlite3"
    mcp.run()
