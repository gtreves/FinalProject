"""Raw SQLite access layer for the retail store database."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from src.config import STORE_DB_PATH


# Columns `get_my_profile` may expose to the agent. Listed explicitly rather than
# selected with `*` so a column added later is withheld until someone decides it
# is safe to show. `is_active` is deliberately absent: it is internal state, and
# login already refuses inactive accounts.
CUSTOMER_PROFILE_COLUMNS = (
    "id",
    "name",
    "email",
    "phone",
    "address_line1",
    "address_line2",
    "city",
    "state_or_province",
    "postal_code",
    "country",
    "signup_date",
)


def get_connection() -> sqlite3.Connection:
    """Open a connection to store.db with Row factory and foreign keys enabled."""
    conn = sqlite3.connect(STORE_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def _rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def find_customer_by_email(email: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM customers WHERE email = ?",
            (email,),
        ).fetchone()
    return _row_to_dict(row)


def get_customer(customer_id: int) -> dict[str, Any] | None:
    """Return the customer-facing profile fields. Feeds the `get_my_profile` tool."""
    columns = ", ".join(CUSTOMER_PROFILE_COLUMNS)
    with get_connection() as conn:
        row = conn.execute(
            f"SELECT {columns} FROM customers WHERE id = ?",
            (customer_id,),
        ).fetchone()
    return _row_to_dict(row)


def list_orders(
    customer_id: int,
    status: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    query = """
        SELECT * FROM orders
        WHERE customer_id = ?
    """
    params: list[Any] = [customer_id]
    if status is not None:
        query += " AND status = ?"
        params.append(status)
    query += " ORDER BY order_date DESC LIMIT ?"
    params.append(limit)

    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return _rows_to_dicts(rows)


def get_order(customer_id: int, order_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM orders WHERE id = ? AND customer_id = ?",
            (order_id, customer_id),
        ).fetchone()
    return _row_to_dict(row)


def get_order_items(order_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                oi.id,
                oi.order_id,
                oi.product_id,
                oi.quantity,
                oi.unit_price,
                oi.line_total,
                p.name AS product_name,
                p.category AS product_category,
                p.sku AS product_sku
            FROM order_items oi
            JOIN products p ON p.id = oi.product_id
            WHERE oi.order_id = ?
            ORDER BY oi.id
            """,
            (order_id,),
        ).fetchall()
    return _rows_to_dicts(rows)


def get_shipment(order_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM shipments WHERE order_id = ? ORDER BY id LIMIT 1",
            (order_id,),
        ).fetchone()
    return _row_to_dict(row)


def get_payments(order_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM payments WHERE order_id = ? ORDER BY created_at",
            (order_id,),
        ).fetchall()
    return _rows_to_dicts(rows)


def get_returns(order_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM returns WHERE order_id = ? ORDER BY requested_at",
            (order_id,),
        ).fetchall()
    return _rows_to_dicts(rows)


def get_order_details(customer_id: int, order_id: int) -> dict[str, Any] | None:
    order = get_order(customer_id, order_id)
    if order is None:
        return None
    return {
        "order": order,
        "items": get_order_items(order_id),
        "shipment": get_shipment(order_id),
        "payments": get_payments(order_id),
        "returns": get_returns(order_id),
    }


OPEN_TICKET_STATUS = "Open"
MAX_TICKET_SUBJECT_CHARS = 120
MAX_TICKET_DESCRIPTION_CHARS = 2000


def _ensure_ticket_schema(conn: sqlite3.Connection) -> None:
    """Add `description` to databases created before the column existed.

    `init_db.py` recreates the database from scratch, which would throw away any
    tickets a customer had already filed, so migrate in place instead.
    """
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(support_tickets)")}
    if columns and "description" not in columns:
        conn.execute("ALTER TABLE support_tickets ADD COLUMN description TEXT")


def list_support_tickets(
    customer_id: int,
    status: str | None = None,
) -> list[dict[str, Any]]:
    query = "SELECT * FROM support_tickets WHERE customer_id = ?"
    params: list[Any] = [customer_id]
    if status is not None:
        query += " AND status = ?"
        params.append(status)
    query += " ORDER BY created_at DESC"

    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return _rows_to_dicts(rows)


def find_open_ticket_by_subject(customer_id: int, subject: str) -> dict[str, Any] | None:
    """Return this customer's open ticket with the same subject, if one exists."""
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM support_tickets
            WHERE customer_id = ?
              AND status = ?
              AND lower(trim(subject)) = lower(trim(?))
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (customer_id, OPEN_TICKET_STATUS, subject),
        ).fetchone()
    return _row_to_dict(row)


def create_support_ticket(
    customer_id: int,
    subject: str,
    description: str | None = None,
    order_id: int | None = None,
) -> dict[str, Any]:
    subject = (subject or "").strip()
    if not subject:
        raise ValueError("A ticket needs a subject.")
    if len(subject) > MAX_TICKET_SUBJECT_CHARS:
        raise ValueError(
            f"Ticket subject must be {MAX_TICKET_SUBJECT_CHARS} characters or fewer."
        )

    description = (description or "").strip() or None
    if description is not None and len(description) > MAX_TICKET_DESCRIPTION_CHARS:
        description = description[:MAX_TICKET_DESCRIPTION_CHARS]

    if order_id is not None and get_order(customer_id, order_id) is None:
        raise ValueError(f"Order {order_id} not found for customer {customer_id}")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        _ensure_ticket_schema(conn)
        cursor = conn.execute(
            """
            INSERT INTO support_tickets
                (customer_id, order_id, subject, description, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (customer_id, order_id, subject, description, OPEN_TICKET_STATUS, now, now),
        )
        ticket_id = cursor.lastrowid
        row = conn.execute(
            "SELECT * FROM support_tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()
        conn.commit()

    result = _row_to_dict(row)
    assert result is not None
    return result
