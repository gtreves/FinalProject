"""Health check endpoint."""

from __future__ import annotations

from fastapi import APIRouter

from src.config import ANTHROPIC_MODEL, MCP_SERVER_URL

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "model": ANTHROPIC_MODEL,
        "mcp_server_url": MCP_SERVER_URL,
    }
