"""The MCP-facing RAG tool must expose the rich description Haiku uses for selection."""

from __future__ import annotations

import pytest

from src.config import DEFAULT_TOP_K
from src.mcp_server.server import mcp
from src.mcp_server.tools_policy import SEARCH_POLICIES_DESCRIPTION


@pytest.mark.asyncio
async def test_search_policies_keeps_the_rich_tool_description():
    tools = {tool.name: tool for tool in await mcp.list_tools()}
    assert "search_policies" in tools

    tool = tools["search_policies"]
    assert tool.description == SEARCH_POLICIES_DESCRIPTION
    assert "returns" in tool.description.lower()
    assert "warranties" in tool.description.lower()

    properties = tool.parameters["properties"]
    assert "query" in properties
    assert "Natural-language" in properties["query"]["description"]
    assert "top_k" in properties
    assert str(DEFAULT_TOP_K) in properties["top_k"]["description"]
    assert tool.parameters.get("required") == ["query"]
