---
name: agentflow-knowledge
description: Search the AgentFlow local document library with source locations.
---

Use the AgentFlow Knowledge MCP server when the task needs facts from uploaded documents.
Call `search_documents(query, limit)` and cite `document` plus `location` from returned hits.
If no hit supports a claim, say the evidence is missing.

Start the server with `uv run --extra integrations python -m agentflow.mcp_server`.
