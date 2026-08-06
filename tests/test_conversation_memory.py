"""Tests for the 20-message conversation memory window."""

from __future__ import annotations

import asyncio

import anthropic
import httpx

from src.agent import loop
from src.agent.loop import customer_memory_lock, run_agent_to_completion
from src.api.deps import AuthenticatedCustomer, get_authenticated_customer
from src.api.main import app
from src.memory import get_conversation_store
from src.memory.memory_store import InMemoryConversationStore
from tests.agent_fakes import ASK_URL, FakeMessageStream, sync, text_response

OTHER_CUSTOMER: AuthenticatedCustomer = {
    "customer_id": 2,
    "email": "other@example.com",
    "access_token": "other-mcp-token",
}


def _messages_sent(mock_anthropic) -> list[list[dict]]:
    """Extract the `messages` kwarg from each Anthropic create() call."""
    return [call.kwargs["messages"] for call in mock_anthropic.messages.create.call_args_list]


def test_ask_includes_prior_turns_on_follow_up(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp()
    mock_anthropic.messages.create.side_effect = [
        text_response("Your last order is #42."),
        text_response("Order #42 shipped yesterday."),
    ]

    first = client.post(ASK_URL, json={"question": "What was my last order?"})
    second = client.post(ASK_URL, json={"question": "When did it ship?"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["history_length"] == 2
    assert second.json()["history_length"] == 4

    second_messages = _messages_sent(mock_anthropic)[1]
    assert second_messages == [
        {"role": "user", "content": "What was my last order?"},
        {"role": "assistant", "content": "Your last order is #42."},
        {"role": "user", "content": "When did it ship?"},
    ]


def test_ask_reset_clears_history_before_question(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp()
    mock_anthropic.messages.create.side_effect = [
        text_response("First answer"),
        text_response("Fresh answer"),
    ]

    client.post(ASK_URL, json={"question": "Hello"})
    response = client.post(ASK_URL, json={"question": "Start over", "reset": True})

    assert response.status_code == 200
    assert response.json()["history_length"] == 2
    assert _messages_sent(mock_anthropic)[1] == [
        {"role": "user", "content": "Start over"},
    ]


def test_delete_conversation_clears_memory(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp()
    mock_anthropic.messages.create.return_value = text_response("ok")

    client.post(ASK_URL, json={"question": "Remember this"})
    cleared = client.delete("/conversation")
    assert cleared.status_code == 200
    assert cleared.json() == {"cleared": True, "history_length": 0}
    assert sync(get_conversation_store().history_length(auth_override["customer_id"])) == 0


def test_memory_is_isolated_per_customer(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp()
    mock_anthropic.messages.create.side_effect = [
        text_response("Answer for customer 1"),
        text_response("Answer for customer 2"),
    ]

    client.post(ASK_URL, json={"question": "Secret for user 1"})

    app.dependency_overrides[get_authenticated_customer] = lambda: OTHER_CUSTOMER
    try:
        response = client.post(ASK_URL, json={"question": "Hello from user 2"})
    finally:
        app.dependency_overrides[get_authenticated_customer] = lambda: auth_override

    assert response.status_code == 200
    other_messages = _messages_sent(mock_anthropic)[1]
    assert other_messages == [{"role": "user", "content": "Hello from user 2"}]
    assert sync(get_conversation_store().history_length(1)) == 2
    assert sync(get_conversation_store().history_length(2)) == 2


def test_memory_trims_to_max_messages(client, auth_override, mock_anthropic, fake_mcp, monkeypatch):
    fake_mcp()
    store = InMemoryConversationStore(max_messages=4)
    monkeypatch.setattr(loop, "get_conversation_store", lambda: store)

    mock_anthropic.messages.create.side_effect = [
        text_response("answer-0"),
        text_response("answer-1"),
        text_response("answer-2"),
        text_response("answer-3"),
    ]

    for i in range(4):
        response = client.post(ASK_URL, json={"question": f"q-{i}"})
        assert response.status_code == 200

    assert sync(store.history_length(auth_override["customer_id"])) == 4
    assert sync(store.get_messages(auth_override["customer_id"])) == [
        {"role": "user", "content": "q-2"},
        {"role": "assistant", "content": "answer-2"},
        {"role": "user", "content": "q-3"},
        {"role": "assistant", "content": "answer-3"},
    ]

    # The 4th LLM call should have received the prior trimmed window + new question.
    sent = _messages_sent(mock_anthropic)[3]
    assert sent == [
        {"role": "user", "content": "q-1"},
        {"role": "assistant", "content": "answer-1"},
        {"role": "user", "content": "q-2"},
        {"role": "assistant", "content": "answer-2"},
        {"role": "user", "content": "q-3"},
    ]


def test_failed_ask_does_not_persist_memory(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp()
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    mock_anthropic.messages.create.side_effect = anthropic.APIError(
        "boom", request=request, body=None
    )

    response = client.post(ASK_URL, json={"question": "will fail"})
    assert response.status_code == 502
    assert sync(get_conversation_store().history_length(auth_override["customer_id"])) == 0


async def test_in_memory_store_trims_on_append():
    store = InMemoryConversationStore(max_messages=2)
    await store.append_exchange(1, "u1", "a1")
    await store.append_exchange(1, "u2", "a2")
    assert await store.get_messages(1) == [
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
    ]


async def test_concurrent_asks_same_customer_serialize(
    mock_anthropic, fake_mcp, monkeypatch
):
    """Two overlapping asks for one customer must not both read the same prior."""
    fake_mcp()
    store = InMemoryConversationStore(max_messages=20)
    monkeypatch.setattr(loop, "get_conversation_store", lambda: store)

    first_in_llm = asyncio.Event()
    release_first = asyncio.Event()
    llm_calls = 0

    class GatedStream(FakeMessageStream):
        async def get_final_message(self):
            nonlocal llm_calls
            llm_calls += 1
            if llm_calls == 1:
                first_in_llm.set()
                await release_first.wait()
            return self._message

    script = mock_anthropic.messages.create
    script.side_effect = [
        text_response("answer-1"),
        text_response("answer-2"),
    ]
    mock_anthropic.messages.stream.side_effect = lambda **kwargs: GatedStream(
        script(**kwargs)
    )

    first = asyncio.create_task(
        run_agent_to_completion("tok", 1, "q1")
    )
    await first_in_llm.wait()

    second = asyncio.create_task(
        run_agent_to_completion("tok", 1, "q2")
    )
    # Without the lock the second turn would read empty history here and race.
    await asyncio.sleep(0.05)
    assert second.done() is False
    assert len(_messages_sent(mock_anthropic)) == 1

    release_first.set()
    results = await asyncio.gather(first, second)

    assert [r.answer for r in results] == ["answer-1", "answer-2"]
    assert await store.get_messages(1) == [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "answer-1"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "answer-2"},
    ]
    assert _messages_sent(mock_anthropic)[1] == [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "answer-1"},
        {"role": "user", "content": "q2"},
    ]


async def test_concurrent_asks_different_customers_overlap(
    mock_anthropic, fake_mcp, monkeypatch
):
    """A slow turn for customer 1 must not stall customer 2."""
    fake_mcp()
    store = InMemoryConversationStore(max_messages=20)
    monkeypatch.setattr(loop, "get_conversation_store", lambda: store)

    customer_1_in_llm = asyncio.Event()
    release_customer_1 = asyncio.Event()
    llm_calls = 0

    class GatedStream(FakeMessageStream):
        async def get_final_message(self):
            nonlocal llm_calls
            llm_calls += 1
            # First stream is customer 1; hold it open while customer 2 finishes.
            if llm_calls == 1:
                customer_1_in_llm.set()
                await release_customer_1.wait()
            return self._message

    script = mock_anthropic.messages.create
    script.side_effect = [
        text_response("for-1"),
        text_response("for-2"),
    ]
    mock_anthropic.messages.stream.side_effect = lambda **kwargs: GatedStream(
        script(**kwargs)
    )

    task_1 = asyncio.create_task(run_agent_to_completion("tok", 1, "from-1"))
    await customer_1_in_llm.wait()

    task_2 = asyncio.create_task(run_agent_to_completion("tok", 2, "from-2"))
    completed_2 = await asyncio.wait_for(task_2, timeout=1.0)
    assert completed_2.answer == "for-2"
    assert task_1.done() is False

    release_customer_1.set()
    completed_1 = await task_1
    assert completed_1.answer == "for-1"
    assert await store.history_length(1) == 2
    assert await store.history_length(2) == 2


async def test_clear_waits_for_in_flight_turn(mock_anthropic, fake_mcp, monkeypatch):
    """DELETE-style clear must not slip between a turn's read and append."""
    fake_mcp()
    store = InMemoryConversationStore(max_messages=20)
    monkeypatch.setattr(loop, "get_conversation_store", lambda: store)

    in_llm = asyncio.Event()
    release_llm = asyncio.Event()
    clear_started = asyncio.Event()
    clear_finished = asyncio.Event()

    class GatedStream(FakeMessageStream):
        async def get_final_message(self):
            in_llm.set()
            await release_llm.wait()
            return self._message

    script = mock_anthropic.messages.create
    script.return_value = text_response("kept")
    mock_anthropic.messages.stream.side_effect = lambda **kwargs: GatedStream(
        script(**kwargs)
    )

    ask = asyncio.create_task(run_agent_to_completion("tok", 1, "remember me"))
    await in_llm.wait()

    async def _clear() -> None:
        clear_started.set()
        async with customer_memory_lock(1):
            await store.clear(1)
        clear_finished.set()

    clearer = asyncio.create_task(_clear())
    await clear_started.wait()
    await asyncio.sleep(0.05)
    assert clear_finished.is_set() is False
    assert await store.history_length(1) == 0  # append has not happened yet

    release_llm.set()
    completed = await ask
    assert completed.answer == "kept"
    assert await store.history_length(1) == 2

    await clearer
    assert await store.history_length(1) == 0
