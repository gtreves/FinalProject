"""Conversation memory backends for the support agent."""

from __future__ import annotations

from src import config as app_config
from src.memory.base import ChatMessage, ConversationStore
from src.memory.memory_store import InMemoryConversationStore
from src.memory.sqlite_store import SqliteConversationStore

__all__ = [
    "ChatMessage",
    "ConversationStore",
    "InMemoryConversationStore",
    "SqliteConversationStore",
    "get_conversation_store",
    "reset_conversation_store_for_tests",
]

_store: ConversationStore | None = None


def _build_store() -> ConversationStore:
    backend = app_config.CONVERSATION_MEMORY_BACKEND
    max_messages = app_config.CONVERSATION_MAX_MESSAGES
    if backend == "memory":
        return InMemoryConversationStore(max_messages=max_messages)
    if backend == "sqlite":
        return SqliteConversationStore(max_messages=max_messages)
    raise RuntimeError(
        f"Unsupported CONVERSATION_MEMORY_BACKEND={backend!r}. "
        "Use 'memory' or 'sqlite'."
    )


def get_conversation_store() -> ConversationStore:
    """Return the process-wide conversation store (created lazily)."""
    global _store
    if _store is None:
        _store = _build_store()
    return _store


def reset_conversation_store_for_tests() -> None:
    """Drop the singleton so the next call rebuilds from current config."""
    global _store
    _store = None
