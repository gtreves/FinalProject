"""Conversation memory abstractions."""

from __future__ import annotations

from typing import Literal, Protocol, TypedDict

ChatRole = Literal["user", "assistant"]


class ChatMessage(TypedDict):
    role: ChatRole
    content: str


class ConversationStore(Protocol):
    """Per-customer chat history used as LLM context (not tool-loop internals).

    Async because the agent loop reads and writes history on the request path
    while serving other customers concurrently. A backend that touches disk or
    the network must be able to yield instead of stalling the event loop; one
    that works purely in memory simply returns immediately.
    """

    async def get_messages(self, customer_id: int) -> list[ChatMessage]:
        """Return the newest messages for this customer, already trimmed to the max window."""

    async def append_exchange(
        self,
        customer_id: int,
        user_content: str,
        assistant_content: str,
    ) -> None:
        """Append a successful user/assistant turn and trim to the max window."""

    async def clear(self, customer_id: int) -> None:
        """Drop all stored messages for this customer."""

    async def history_length(self, customer_id: int) -> int:
        """Number of stored messages currently kept for this customer."""
