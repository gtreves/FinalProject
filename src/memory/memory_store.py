"""Process-local in-memory conversation store."""

from __future__ import annotations

from threading import Lock

from src.memory.base import ChatMessage


class InMemoryConversationStore:
    """Thread-safe dict of customer_id -> message list.

    The methods are `async` to satisfy `ConversationStore`, but none of them
    await: dict work is fast enough that offloading it would cost more than it
    saves. No coroutine yields while the lock is held, so the lock only ever
    guards genuine cross-thread access.
    """

    def __init__(self, max_messages: int) -> None:
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        self._max_messages = max_messages
        self._histories: dict[int, list[ChatMessage]] = {}
        self._lock = Lock()

    async def get_messages(self, customer_id: int) -> list[ChatMessage]:
        with self._lock:
            history = self._histories.get(customer_id, [])
            return [ChatMessage(role=m["role"], content=m["content"]) for m in history]

    async def append_exchange(
        self,
        customer_id: int,
        user_content: str,
        assistant_content: str,
    ) -> None:
        with self._lock:
            history = self._histories.setdefault(customer_id, [])
            history.append(ChatMessage(role="user", content=user_content))
            history.append(ChatMessage(role="assistant", content=assistant_content))
            if len(history) > self._max_messages:
                del history[: len(history) - self._max_messages]

    async def clear(self, customer_id: int) -> None:
        with self._lock:
            self._histories.pop(customer_id, None)

    async def history_length(self, customer_id: int) -> int:
        with self._lock:
            return len(self._histories.get(customer_id, []))
