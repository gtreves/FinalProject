"""Tests for support ticket creation, the duplicate guard, and the schema migration."""

from __future__ import annotations

import sqlite3

import pytest

from src.db import store as db_store
from src.mcp_server.tools_customer import open_support_ticket

CUSTOMER_ID = 1
OTHER_CUSTOMER_ID = 2

_SCHEMA = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT,
    address_line1 TEXT,
    address_line2 TEXT,
    city TEXT NOT NULL,
    state_or_province TEXT,
    postal_code TEXT NOT NULL,
    country TEXT NOT NULL,
    signup_date TEXT NOT NULL,
    is_active INTEGER DEFAULT 1
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    order_date TEXT NOT NULL,
    status TEXT NOT NULL,
    total_amount REAL NOT NULL,
    shipping_cost REAL,
    shipping_address_snapshot TEXT,
    delivery_date TEXT
);

INSERT INTO customers VALUES
    (1, 'Jane', 'jane@example.com', NULL, NULL, NULL, 'Haifa', NULL, '3100', 'IL', '2024-01-01', 1),
    (2, 'Sam', 'sam@example.com', NULL, NULL, NULL, 'Haifa', NULL, '3100', 'IL', '2024-01-01', 1);

INSERT INTO orders VALUES
    (1001, 1, '2025-03-01', 'Shipped', 50.0, 0.0, NULL, NULL),
    (2002, 2, '2025-03-01', 'Shipped', 50.0, 0.0, NULL, NULL);
"""

_TICKETS_CURRENT = """
CREATE TABLE support_tickets (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    order_id INTEGER,
    subject TEXT NOT NULL,
    description TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT
);
"""

# The shape the table had before F4 added `description`.
_TICKETS_LEGACY = """
CREATE TABLE support_tickets (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    order_id INTEGER,
    subject TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT
);
"""


def _make_db(tmp_path, monkeypatch, tickets_schema: str = _TICKETS_CURRENT):
    db_path = tmp_path / "store.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(_SCHEMA + tickets_schema)
    conn.commit()
    conn.close()
    monkeypatch.setattr(db_store, "STORE_DB_PATH", db_path)
    return db_path


@pytest.fixture
def db(tmp_path, monkeypatch):
    return _make_db(tmp_path, monkeypatch)


# --------------------------------------------------------------------------- #
# Creating tickets
# --------------------------------------------------------------------------- #


def test_ticket_records_subject_description_and_order(db):
    result = open_support_ticket(
        CUSTOMER_ID,
        subject="Package arrived damaged",
        description="Customer reports a crushed box on order 1001. Shipment shows delivered.",
        order_id=1001,
    )

    assert result["created"] is True
    ticket = result["ticket"]
    assert ticket["subject"] == "Package arrived damaged"
    assert ticket["description"].startswith("Customer reports a crushed box")
    assert ticket["order_id"] == 1001
    assert ticket["customer_id"] == CUSTOMER_ID
    assert ticket["status"] == "Open"


def test_ticket_without_an_order_is_allowed(db):
    result = open_support_ticket(CUSTOMER_ID, subject="General billing question")

    assert result["created"] is True
    assert result["ticket"]["order_id"] is None
    assert result["ticket"]["description"] is None


def test_ticket_appears_in_the_customers_ticket_list(db):
    open_support_ticket(CUSTOMER_ID, subject="Refund not received")

    tickets = db_store.list_support_tickets(CUSTOMER_ID, status="Open")
    assert [t["subject"] for t in tickets] == ["Refund not received"]
    assert db_store.list_support_tickets(OTHER_CUSTOMER_ID) == []


# --------------------------------------------------------------------------- #
# Duplicate guard
# --------------------------------------------------------------------------- #


def test_repeat_call_returns_the_existing_ticket_instead_of_filing_again(db):
    first = open_support_ticket(CUSTOMER_ID, subject="Package arrived damaged")
    second = open_support_ticket(CUSTOMER_ID, subject="  package ARRIVED damaged  ")

    assert first["created"] is True
    assert second["created"] is False
    assert "already exists" in second["reason"]
    assert second["ticket"]["id"] == first["ticket"]["id"]
    assert len(db_store.list_support_tickets(CUSTOMER_ID)) == 1


def test_duplicate_guard_is_scoped_to_one_customer(db):
    open_support_ticket(CUSTOMER_ID, subject="Package arrived damaged")
    other = open_support_ticket(OTHER_CUSTOMER_ID, subject="Package arrived damaged")

    assert other["created"] is True
    assert len(db_store.list_support_tickets(OTHER_CUSTOMER_ID)) == 1


def test_a_closed_ticket_does_not_block_a_new_one(db):
    first = open_support_ticket(CUSTOMER_ID, subject="Package arrived damaged")

    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE support_tickets SET status = 'Closed' WHERE id = ?",
            (first["ticket"]["id"],),
        )

    second = open_support_ticket(CUSTOMER_ID, subject="Package arrived damaged")
    assert second["created"] is True
    assert second["ticket"]["id"] != first["ticket"]["id"]


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


def test_order_belonging_to_someone_else_is_rejected(db):
    result = open_support_ticket(CUSTOMER_ID, subject="Where is it?", order_id=2002)

    assert result["created"] is False
    assert "not found" in result["error"]
    assert db_store.list_support_tickets(CUSTOMER_ID) == []


def test_blank_subject_is_rejected(db):
    result = open_support_ticket(CUSTOMER_ID, subject="   ")

    assert result["created"] is False
    assert "subject" in result["error"].lower()


def test_overlong_subject_is_rejected(db):
    result = open_support_ticket(CUSTOMER_ID, subject="x" * 200)

    assert result["created"] is False
    assert "120 characters" in result["error"]


def test_overlong_description_is_truncated_rather_than_rejected(db):
    result = open_support_ticket(
        CUSTOMER_ID,
        subject="Long story",
        description="y" * 5000,
    )

    assert result["created"] is True
    assert len(result["ticket"]["description"]) == db_store.MAX_TICKET_DESCRIPTION_CHARS


# --------------------------------------------------------------------------- #
# Migration
# --------------------------------------------------------------------------- #


def test_existing_database_gains_the_description_column_without_losing_tickets(
    tmp_path, monkeypatch
):
    db_path = _make_db(tmp_path, monkeypatch, tickets_schema=_TICKETS_LEGACY)

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO support_tickets
                (customer_id, order_id, subject, status, created_at, updated_at)
            VALUES (1, NULL, 'Filed before the migration', 'Open', '2025-01-01', '2025-01-01')
            """
        )

    result = open_support_ticket(
        CUSTOMER_ID, subject="Filed after", description="now with context"
    )

    assert result["created"] is True
    assert result["ticket"]["description"] == "now with context"

    subjects = {t["subject"] for t in db_store.list_support_tickets(CUSTOMER_ID)}
    assert subjects == {"Filed before the migration", "Filed after"}
