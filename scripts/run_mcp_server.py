"""Run the FastMCP store support server (streamable-http)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import MCP_SERVER_HOST, MCP_SERVER_PORT
from src.mcp_server.server import mcp


def main() -> None:
    asyncio.run(
        mcp.run_http_async(
            transport="streamable-http",
            host=MCP_SERVER_HOST,
            port=MCP_SERVER_PORT,
        )
    )


if __name__ == "__main__":
    main()
