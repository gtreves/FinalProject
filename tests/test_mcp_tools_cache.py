"""Tool schema list is cached across requests; sessions stay per-request."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.api import mcp_client
from src.api.mcp_client import McpToolClient, invalidate_tools_cache


def _mcp_tool(name: str = "search_policies") -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        description=f"desc for {name}",
        inputSchema={"type": "object", "properties": {}},
    )


@pytest.fixture(autouse=True)
def _fresh_cache():
    invalidate_tools_cache()
    yield
    invalidate_tools_cache()


async def test_list_anthropic_tools_uses_cache_within_ttl(monkeypatch):
    list_tools = AsyncMock(return_value=[_mcp_tool()])
    fake_client = MagicMock()
    fake_client.list_tools = list_tools
    fake_client.__aenter__ = AsyncMock(return_value=fake_client)
    fake_client.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(mcp_client, "Client", MagicMock(return_value=fake_client))
    monkeypatch.setattr(mcp_client, "MCP_TOOLS_CACHE_TTL_SECONDS", 60.0)

    async with McpToolClient("tok-a") as a:
        first = await a.list_anthropic_tools()
    async with McpToolClient("tok-b") as b:
        second = await b.list_anthropic_tools()

    assert first == second
    assert first[0]["name"] == "search_policies"
    assert list_tools.await_count == 1


async def test_list_anthropic_tools_refreshes_after_ttl(monkeypatch):
    list_tools = AsyncMock(
        side_effect=[
            [_mcp_tool("search_policies")],
            [_mcp_tool("get_my_profile")],
        ]
    )
    fake_client = MagicMock()
    fake_client.list_tools = list_tools
    fake_client.__aenter__ = AsyncMock(return_value=fake_client)
    fake_client.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(mcp_client, "Client", MagicMock(return_value=fake_client))
    monkeypatch.setattr(mcp_client, "MCP_TOOLS_CACHE_TTL_SECONDS", 60.0)

    clock = {"now": 100.0}
    monkeypatch.setattr(mcp_client.time, "monotonic", lambda: clock["now"])

    async with McpToolClient("tok") as client:
        first = await client.list_anthropic_tools()
        clock["now"] = 161.0  # past TTL
        second = await client.list_anthropic_tools()

    assert first[0]["name"] == "search_policies"
    assert second[0]["name"] == "get_my_profile"
    assert list_tools.await_count == 2


async def test_call_tool_error_invalidates_cache(monkeypatch):
    list_tools = AsyncMock(
        side_effect=[
            [_mcp_tool("search_policies")],
            [_mcp_tool("search_policies")],
        ]
    )
    call_tool = AsyncMock(side_effect=RuntimeError("mcp down"))
    fake_client = MagicMock()
    fake_client.list_tools = list_tools
    fake_client.call_tool = call_tool
    fake_client.__aenter__ = AsyncMock(return_value=fake_client)
    fake_client.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(mcp_client, "Client", MagicMock(return_value=fake_client))
    monkeypatch.setattr(mcp_client, "MCP_TOOLS_CACHE_TTL_SECONDS", 60.0)

    async with McpToolClient("tok") as client:
        await client.list_anthropic_tools()
        with pytest.raises(RuntimeError, match="mcp down"):
            await client.call_tool("search_policies", {"query": "x"})
        await client.list_anthropic_tools()

    assert list_tools.await_count == 2
