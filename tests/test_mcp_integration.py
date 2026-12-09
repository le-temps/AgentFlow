"""Verify the public knowledge MCP contract against the real SDK."""

import importlib.util
import tempfile
import unittest
from pathlib import Path

from agentflow.persistence import store

from agentflow.retrieval import knowledge


@unittest.skipUnless(importlib.util.find_spec("mcp"), "Install integrations extra")
class MCPIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "test.sqlite3"
        store.init()

    async def asyncTearDown(self):
        store.DB_PATH = self.original
        self.temp.cleanup()

    async def test_search_documents_returns_source_location_and_rank(self):
        from mcp import Client

        from agentflow.mcp_server import mcp

        knowledge.add_document(None, "plan.txt", b"PROJECT BUDGET 100 YUAN")
        async with Client(mcp) as client:
            tools = await client.list_tools()
            self.assertIn("search_documents", [tool.name for tool in tools.tools])
            result = await client.call_tool("search_documents", {"query": "BUDGET"})
        self.assertFalse(result.is_error)
        hits = result.structured_content
        if isinstance(hits, dict) and "result" in hits:
            hits = hits["result"]
        self.assertEqual(hits[0]["document"], "plan.txt")
        self.assertEqual(hits[0]["location"], "text, char 1")
        self.assertIn("rank", hits[0])


if __name__ == "__main__":
    unittest.main()
