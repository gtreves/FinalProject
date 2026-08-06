"""Shared fakes/fixtures for agent tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable
from types import SimpleNamespace
from typing import TypeVar
from unittest.mock import MagicMock

import pytest

from src.agent import loop

ASK_URL = "/ask"

T = TypeVar("T")


def sync(awaitable: Awaitable[T]) -> T:
    """Resolve a conversation-store coroutine from a synchronous test.

    Most tests drive the app through `TestClient`, which is synchronous and runs
    its own event loop, so they cannot simply `await` the store when asserting on
    what it holds afterwards.
    """
    return asyncio.run(_resolve(awaitable))


async def _resolve(awaitable: Awaitable[T]) -> T:
    return await awaitable


def text_response(text: str, stop_reason: str = "end_turn") -> SimpleNamespace:
    """A fake Anthropic Message containing only a final text answer."""
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="text", text=text)],
    )


def tool_use_response(
    name: str, tool_input: dict, tool_id: str = "toolu_1", text: str | None = None
) -> SimpleNamespace:
    """A fake Anthropic Message that requests a single tool call."""
    content = []
    if text is not None:
        content.append(SimpleNamespace(type="text", text=text))
    content.append(
        SimpleNamespace(type="tool_use", id=tool_id, name=name, input=tool_input)
    )
    return SimpleNamespace(stop_reason="tool_use", content=content)


class FakeMessageStream:
    """Stands in for `AsyncMessageStreamManager` around a pre-built fake Message.

    Replays the message's text blocks through `text_stream` one block at a time,
    which is enough to exercise the loop's delta handling.
    """

    def __init__(self, message: SimpleNamespace) -> None:
        self._message = message

    async def __aenter__(self) -> "FakeMessageStream":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    @property
    def text_stream(self) -> AsyncIterator[str]:
        async def _chunks() -> AsyncIterator[str]:
            for block in self._message.content:
                if block.type == "text":
                    yield block.text

        return _chunks()

    async def get_final_message(self) -> SimpleNamespace:
        return self._message


class FakeMcpToolClient:
    """Drop-in async-context-manager replacement for `McpToolClient`."""

    def __init__(
        self,
        access_token: str,
        tools: list[dict] | None = None,
        tool_results: dict[str, str] | None = None,
    ) -> None:
        self.access_token = access_token
        self._tools = tools if tools is not None else []
        self._tool_results = tool_results or {}
        self.calls: list[tuple[str, dict]] = []

    async def __aenter__(self) -> "FakeMcpToolClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def list_anthropic_tools(self) -> list[dict]:
        return self._tools

    async def call_tool(self, name: str, arguments: dict) -> str:
        self.calls.append((name, dict(arguments)))
        return self._tool_results.get(name, "")


@pytest.fixture(autouse=True)
def _reset_anthropic_client_cache():
    """`loop._client` is a module-level singleton; never let it leak between tests."""
    loop._client = None
    loop._customer_locks.clear()
    yield
    loop._client = None
    loop._customer_locks.clear()


@pytest.fixture
def mock_anthropic(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Replace `get_anthropic_client()` so the loop never hits a real API.

    The loop streams, but tests script turns through `messages.create` because
    that reads naturally and records calls. Each `messages.stream(...)` pulls the
    next scripted Message from `create`, so `side_effect`, `return_value`,
    `call_count`, and `call_args_list` all behave as they would on a real client.
    """
    mock_client = MagicMock(name="anthropic.AsyncAnthropic")
    script = mock_client.messages.create

    def _stream(**kwargs: object) -> FakeMessageStream:
        return FakeMessageStream(script(**kwargs))

    mock_client.messages.stream = MagicMock(side_effect=_stream)
    monkeypatch.setattr(loop, "get_anthropic_client", lambda: mock_client)
    return mock_client


@pytest.fixture
def fake_mcp(monkeypatch: pytest.MonkeyPatch):
    """Install a fake MCP client factory in place of `McpToolClient`."""
    created: list[FakeMcpToolClient] = []

    def _install(
        tools: list[dict] | None = None,
        tool_results: dict[str, str] | None = None,
    ) -> None:
        def _factory(access_token: str) -> FakeMcpToolClient:
            fake = FakeMcpToolClient(access_token, tools=tools, tool_results=tool_results)
            created.append(fake)
            return fake

        monkeypatch.setattr(loop, "McpToolClient", _factory)

    _install.created = created
    return _install
