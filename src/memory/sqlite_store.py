"""SQLite-backed conversation store (optional; enabled via config).

`sqlite3` is blocking, so every query runs on a worker thread. Without that, a
single customer's history read would stall the event loop for every other
customer being served at the same time.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from src.db.store import get_connection
from src.memory.base import ChatMessage

_ENSURE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS conversation_messages (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers(id)
);
CREATE INDEX IF NOT EXISTS idx_conversation_customer_created
    ON conversation_messages(customer_id, created_at, id);
"""


class SqliteConversationStore:
    """Persists chat turns in store.db; creates the table on first use if missing.

    Each public method is a thin async wrapper over the synchronous query below
    it, so the blocking work happens off the event loop.
    """

    def __init__(self, max_messages: int) -> None:
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        self._max_messages = max_messages
        # One-off DDL during construction. Every call after this is offloaded.
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with get_connection() as conn:
            conn.executescript(_ENSURE_TABLE_SQL)

    async def get_messages(self, customer_id: int) -> list[ChatMessage]:
        return await asyncio.to_thread(self._get_messages, customer_id)

    async def append_exchange(
        self,
        customer_id: int,
        user_content: str,
        assistant_content: str,
    ) -> None:
        await asyncio.to_thread(
            self._append_exchange, customer_id, user_content, assistant_content
        )

    async def clear(self, customer_id: int) -> None:
        await asyncio.to_thread(self._clear, customer_id)

    async def history_length(self, customer_id: int) -> int:
        return await asyncio.to_thread(self._history_length, customer_id)

    # ---------------------------------------------------------------- queries

    def _get_messages(self, customer_id: int) -> list[ChatMessage]:
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT role, content FROM (
                    SELECT role, content, id
                    FROM conversation_messages
                    WHERE customer_id = ?
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (customer_id, self._max_messages),
            ).fetchall()
        return [ChatMessage(role=row["role"], content=row["content"]) for row in rows]

    def _append_exchange(
        self,
        customer_id: int,
        user_content: str,
        assistant_content: str,
    ) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO conversation_messages (customer_id, role, content, created_at)
                VALUES (?, 'user', ?, ?)
                """,
                (customer_id, user_content, now),
            )
            conn.execute(
                """
                INSERT INTO conversation_messages (customer_id, role, content, created_at)
                VALUES (?, 'assistant', ?, ?)
                """,
                (customer_id, assistant_content, now),
            )
            overflow = conn.execute(
                """
                SELECT id FROM conversation_messages
                WHERE customer_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT -1 OFFSET ?
                """,
                (customer_id, self._max_messages),
            ).fetchall()
            if overflow:
                ids = [row["id"] for row in overflow]
                placeholders = ",".join("?" * len(ids))
                conn.execute(
                    f"DELETE FROM conversation_messages WHERE id IN ({placeholders})",
                    ids,
                )

    def _clear(self, customer_id: int) -> None:
        with get_connection() as conn:
            conn.execute(
                "DELETE FROM conversation_messages WHERE customer_id = ?",
                (customer_id,),
            )

    def _history_length(self, customer_id: int) -> int:
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS n FROM (
                    SELECT id FROM conversation_messages
                    WHERE customer_id = ?
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                )
                """,
                (customer_id, self._max_messages),
            ).fetchone()
        return int(row["n"]) if row is not None else 0
