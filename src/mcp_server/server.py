"""FastMCP server with JWT verification for customer-scoped store tools."""

from __future__ import annotations

from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import JWTVerifier

from src.config import JWT_AUDIENCE, JWT_ISSUER, JWT_SECRET
from src.mcp_server import tools_customer, tools_policy

verifier = JWTVerifier(
    public_key=JWT_SECRET,
    issuer=JWT_ISSUER,
    audience=JWT_AUDIENCE,
    algorithm="HS256",
)

mcp = FastMCP(
    name="Store Support MCP Server",
    auth=verifier,
)

tools_customer.register(mcp)
tools_policy.register(mcp)
