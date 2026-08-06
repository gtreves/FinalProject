"""Customer-scoped MCP tools; identity comes from the verified JWT only.

Tool handlers are async so sync SQLite work can be offloaded with
`asyncio.to_thread`, keeping the MCP server's event loop free under load.
JWT identity is always resolved on the event loop before any offload.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token
from pydantic import Field

from src.db import store


def _verified_customer_id() -> int:
    token = get_access_token()
    if token is None:
        raise PermissionError("Authentication required.")
    subject = token.claims.get("sub")
    if subject is None:
        raise PermissionError("Token is missing customer identity.")
    return int(subject)


def open_support_ticket(
    customer_id: int,
    subject: str,
    description: str | None = None,
    order_id: int | None = None,
) -> dict[str, Any]:
    """Create a ticket unless an identical open one already exists.

    Returning the existing ticket rather than filing a duplicate keeps the agent
    honest across turns: if it re-calls the tool after already escalating, the
    customer gets one ticket and the model is told which.
    """
    existing = store.find_open_ticket_by_subject(customer_id, subject)
    if existing is not None:
        return {
            "created": False,
            "reason": "An open ticket with this subject already exists.",
            "ticket": existing,
        }

    try:
        ticket = store.create_support_ticket(
            customer_id,
            subject=subject,
            description=description,
            order_id=order_id,
        )
    except ValueError as exc:
        return {"created": False, "error": str(exc)}

    return {"created": True, "ticket": ticket}


def register(mcp: FastMCP) -> None:
    @mcp.tool
    async def get_my_profile() -> dict[str, Any]:
        """Return the authenticated customer's profile."""
        customer_id = _verified_customer_id()
        profile = await asyncio.to_thread(store.get_customer, customer_id)
        if profile is None:
            return {"error": "Customer profile not found."}
        return profile

    @mcp.tool
    async def list_my_orders(
        status: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        """List the authenticated customer's orders, optionally filtered by status."""
        customer_id = _verified_customer_id()
        return await asyncio.to_thread(
            store.list_orders, customer_id, status=status, limit=limit
        )

    @mcp.tool
    async def get_order_details(order_id: int) -> dict[str, Any]:
        """Return order details including items, shipment, payments, and returns."""
        customer_id = _verified_customer_id()
        details = await asyncio.to_thread(store.get_order_details, customer_id, order_id)
        if details is None:
            return {"error": "Order not found."}
        return details

    @mcp.tool
    async def list_my_support_tickets(
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List the customer's existing support tickets.

        Check this before opening a new ticket so you don't escalate something
        that is already being handled. Filter by status such as "Open".
        """
        customer_id = _verified_customer_id()
        return await asyncio.to_thread(
            store.list_support_tickets, customer_id, status=status
        )

    @mcp.tool
    async def create_support_ticket(
        subject: Annotated[
            str,
            Field(
                description=(
                    "One-line summary of the problem, as you would title it for a "
                    "human agent. Confirm this wording with the customer first."
                ),
                max_length=store.MAX_TICKET_SUBJECT_CHARS,
            ),
        ],
        description: Annotated[
            str | None,
            Field(
                description=(
                    "Full context for the human agent picking this up: what the "
                    "customer asked, what you already checked, and what is still "
                    "unresolved."
                ),
            ),
        ] = None,
        order_id: Annotated[
            int | None,
            Field(description="The order this is about, when it concerns one."),
        ] = None,
    ) -> dict[str, Any]:
        """Escalate to a human by filing a support ticket for this customer.

        Use this when you cannot resolve the issue from their orders, their
        account, or store policy, or when they ask for a person. Only call it
        after the customer has agreed to it in their latest message.

        Returns `created: false` with the existing ticket if they already have an
        open one with the same subject.
        """
        customer_id = _verified_customer_id()
        return await asyncio.to_thread(
            open_support_ticket,
            customer_id,
            subject,
            description,
            order_id,
        )
