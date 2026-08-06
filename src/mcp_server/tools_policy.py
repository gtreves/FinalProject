"""Public policy-search MCP tool (no customer scoping required).

The handler is async so the sync Chroma / embedding query can run in a worker
thread via `asyncio.to_thread`, keeping the MCP event loop responsive.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from src.config import DEFAULT_TOP_K
from src.Rag.tools.policy_search import run as search_policies_run

SEARCH_POLICIES_DESCRIPTION = (
    "Search the customer support policy knowledge base for relevant documents. "
    "Use this when answering questions about returns, refunds, shipping, "
    "cancellations, warranties, or other store policies."
)


def register(mcp: FastMCP) -> None:
    @mcp.tool(description=SEARCH_POLICIES_DESCRIPTION)
    async def search_policies(
        query: Annotated[
            str,
            Field(
                description=(
                    "Natural-language search query describing the policy topic."
                ),
            ),
        ],
        top_k: Annotated[
            int | None,
            Field(
                description=(
                    f"Number of policy documents to retrieve (default {DEFAULT_TOP_K})."
                ),
            ),
        ] = None,
    ) -> str:
        return await asyncio.to_thread(search_policies_run, query, top_k)
