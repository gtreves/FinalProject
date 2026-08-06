"""Async MCP client wrapper for the agent tool-use loop."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import mcp.types
from fastmcp import Client

from src.config import MCP_SERVER_URL, MCP_TOOLS_CACHE_TTL_SECONDS

logger = logging.getLogger(__name__)

# Tool schemas essentially never change at runtime. Cache the Anthropic-shaped
# list so every /ask does not pay for a list_tools round-trip. The per-request
# session still opens — it carries the caller's JWT and must not be shared.
_cached_tools: list[dict[str, Any]] | None = None
_cached_at: float = 0.0


def _mcp_endpoint_url() -> str:
    return f"{MCP_SERVER_URL.rstrip('/')}/mcp"


def mcp_tool_to_anthropic(tool: mcp.types.Tool) -> dict[str, Any]:
    return {
        "name": tool.name,
        "description": tool.description or "",
        "input_schema": tool.inputSchema,
    }


def tool_result_to_text(result: Any) -> str:
    if result.content:
        text_blocks = [
            block.text
            for block in result.content
            if isinstance(block, mcp.types.TextContent)
        ]
        if text_blocks:
            return "\n".join(text_blocks)

    if result.data is not None:
        if isinstance(result.data, str):
            return result.data
        return json.dumps(result.data, default=str)

    if result.structured_content is not None:
        return json.dumps(result.structured_content, default=str)

    return ""


def invalidate_tools_cache() -> None:
    """Drop the cached schema list (tests, or after an MCP failure)."""
    global _cached_tools, _cached_at
    _cached_tools = None
    _cached_at = 0.0


def _cache_fresh(now: float) -> bool:
    return (
        _cached_tools is not None
        and (now - _cached_at) < MCP_TOOLS_CACHE_TTL_SECONDS
    )


class McpToolClient:
    """Thin wrapper around fastmcp.Client authenticated with the caller's JWT."""

    def __init__(self, access_token: str) -> None:
        self._access_token = access_token
        self._client = Client(_mcp_endpoint_url(), auth=access_token)

    async def __aenter__(self) -> McpToolClient:
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self._client.__aexit__(*args)

    async def list_anthropic_tools(self) -> list[dict[str, Any]]:
        global _cached_tools, _cached_at
        now = time.monotonic()
        if _cache_fresh(now):
            assert _cached_tools is not None
            return list(_cached_tools)

        try:
            tools = await self._client.list_tools()
        except Exception:
            invalidate_tools_cache()
            raise

        converted = [mcp_tool_to_anthropic(tool) for tool in tools]
        _cached_tools = converted
        _cached_at = time.monotonic()
        logger.debug("Cached %d MCP tool schemas for %.0fs", len(converted), MCP_TOOLS_CACHE_TTL_SECONDS)
        return list(converted)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        try:
            result = await self._client.call_tool(name, arguments)
        except Exception:
            # A failed call may mean the server restarted or schemas drifted.
            # Drop the cache so the next turn re-lists instead of reusing stale tools.
            invalidate_tools_cache()
            raise
        return tool_result_to_text(result)
