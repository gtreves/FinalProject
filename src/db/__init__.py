"""SQLite store database access layer."""

from src.db.store import (
    create_support_ticket,
    find_customer_by_email,
    get_connection,
    get_customer,
    get_order,
    get_order_details,
    get_order_items,
    get_payments,
    get_returns,
    get_shipment,
    list_orders,
    list_support_tickets,
)

__all__ = [
    "create_support_ticket",
    "find_customer_by_email",
    "get_connection",
    "get_customer",
    "get_order",
    "get_order_details",
    "get_order_items",
    "get_payments",
    "get_returns",
    "get_shipment",
    "list_orders",
    "list_support_tickets",
]
