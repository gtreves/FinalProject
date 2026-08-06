"""Tests for the `/ws/chat` streaming transport.

The Anthropic client and MCP server are faked exactly as in the `/ask` tests, so
only the handshake, framing, and event ordering are under test here.
"""

from __future__ import annotations

import anthropic
import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.auth.security import create_access_token
from src.memory import get_conversation_store
from tests.agent_fakes import sync, text_response, tool_use_response

WS_URL = "/ws/chat"
WS_UNAUTHORIZED = 4401


@pytest.fixture
def token() -> str:
    return create_access_token(customer_id=1, email="jane@example.com")


def _drain(ws) -> list[dict]:
    """Collect frames until the terminal `completed` or `error` event."""
    events: list[dict] = []
    while True:
        event = ws.receive_json()
        events.append(event)
        if event["kind"] in {"completed", "error"}:
            return events


def _kinds(events: list[dict]) -> list[str]:
    return [event["kind"] for event in events]


# --------------------------------------------------------------------------- #
# Handshake
# --------------------------------------------------------------------------- #


def test_handshake_with_valid_token_returns_ready(client: TestClient, token: str):
    with client.websocket_connect(WS_URL) as ws:
        ws.send_json({"token": token})
        ready = ws.receive_json()

    assert ready["kind"] == "ready"
    assert ready["customer_id"] == 1


def test_handshake_without_token_is_rejected(client: TestClient):
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(WS_URL) as ws:
            ws.send_json({})
            ws.receive_json()

    assert exc_info.value.code == WS_UNAUTHORIZED


def test_handshake_with_malformed_token_is_rejected(client: TestClient):
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(WS_URL) as ws:
            ws.send_json({"token": "not-a-real-jwt"})
            ws.receive_json()

    assert exc_info.value.code == WS_UNAUTHORIZED


# --------------------------------------------------------------------------- #
# Streaming a turn
# --------------------------------------------------------------------------- #


def test_direct_answer_streams_deltas_then_completes(
    client: TestClient, token: str, mock_anthropic, fake_mcp
):
    fake_mcp(tools=[{"name": "search_policies", "description": "", "input_schema": {}}])
    mock_anthropic.messages.create.return_value = text_response("Returns take 30 days.")

    with client.websocket_connect(WS_URL) as ws:
        ws.send_json({"token": token})
        ws.receive_json()
        ws.send_json({"question": "What is your return policy?"})
        events = _drain(ws)

    assert _kinds(events) == [
        "tools_resolved",
        "turn_started",
        "answer_delta",
        "turn_completed",
        "completed",
    ]

    assert events[0]["tools"] == ["search_policies"]
    assert events[2]["text"] == "Returns take 30 days."
    assert events[3]["used_tools"] is False

    completed = events[-1]
    assert completed["answer"] == "Returns take 30 days."
    assert completed["history_length"] == 2
    assert completed["steps"] == []


def test_tool_turn_streams_start_and_result_before_the_answer(
    client: TestClient, token: str, mock_anthropic, fake_mcp
):
    fake_mcp(tool_results={"search_policies": "Refunds land in 5 business days."})
    mock_anthropic.messages.create.side_effect = [
        tool_use_response(
            "search_policies", {"query": "refunds"}, text="Let me check that policy."
        ),
        text_response("Refunds land in 5 business days."),
    ]

    with client.websocket_connect(WS_URL) as ws:
        ws.send_json({"token": token})
        ws.receive_json()
        ws.send_json({"question": "When do I get my refund?"})
        events = _drain(ws)

    assert _kinds(events) == [
        "tools_resolved",
        "turn_started",
        "answer_delta",
        "reasoning",
        "turn_completed",
        "tool_started",
        "tool_call",
        "turn_started",
        "answer_delta",
        "turn_completed",
        "completed",
    ]

    # The first turn's text was thinking-out-loud, and the client is told so.
    assert events[2]["text"] == "Let me check that policy."
    assert events[3]["text"] == "Let me check that policy."
    assert events[4]["used_tools"] is True

    assert events[5] == {
        "kind": "tool_started",
        "turn": 1,
        "name": "search_policies",
        "input": {"query": "refunds"},
    }
    assert events[6]["output"] == "Refunds land in 5 business days."
    assert events[6]["duration_ms"] >= 0

    assert events[-1]["answer"] == "Refunds land in 5 business days."


def test_socket_stays_open_for_follow_up_questions(
    client: TestClient, token: str, mock_anthropic, fake_mcp
):
    fake_mcp()
    mock_anthropic.messages.create.side_effect = [
        text_response("Your last order is #42."),
        text_response("It shipped yesterday."),
    ]

    with client.websocket_connect(WS_URL) as ws:
        ws.send_json({"token": token})
        ws.receive_json()

        ws.send_json({"question": "What was my last order?"})
        first = _drain(ws)[-1]

        ws.send_json({"question": "When did it ship?"})
        second = _drain(ws)[-1]

    assert first["history_length"] == 2
    assert second["history_length"] == 4
    assert second["answer"] == "It shipped yesterday."


def test_reset_flag_clears_memory_before_answering(
    client: TestClient, token: str, mock_anthropic, fake_mcp
):
    fake_mcp()
    mock_anthropic.messages.create.side_effect = [
        text_response("First answer."),
        text_response("Fresh answer."),
    ]

    with client.websocket_connect(WS_URL) as ws:
        ws.send_json({"token": token})
        ws.receive_json()
        ws.send_json({"question": "Hello"})
        _drain(ws)
        ws.send_json({"question": "Start over", "reset": True})
        completed = _drain(ws)[-1]

    assert completed["history_length"] == 2
    sent = mock_anthropic.messages.create.call_args_list[1].kwargs["messages"]
    assert sent == [{"role": "user", "content": "Start over"}]


# --------------------------------------------------------------------------- #
# Error handling
# --------------------------------------------------------------------------- #


def test_empty_question_returns_an_error_frame_without_closing(
    client: TestClient, token: str, mock_anthropic, fake_mcp
):
    fake_mcp()
    mock_anthropic.messages.create.return_value = text_response("Recovered fine.")

    with client.websocket_connect(WS_URL) as ws:
        ws.send_json({"token": token})
        ws.receive_json()

        ws.send_json({"question": "   "})
        error = ws.receive_json()

        ws.send_json({"question": "Still there?"})
        completed = _drain(ws)[-1]

    assert error["kind"] == "error"
    assert "non-empty question" in error["message"]
    assert completed["answer"] == "Recovered fine."


def test_anthropic_failure_is_reported_and_memory_is_untouched(
    client: TestClient, token: str, mock_anthropic, fake_mcp
):
    fake_mcp()
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    mock_anthropic.messages.create.side_effect = anthropic.APIError(
        "upstream overloaded", request=request, body=None
    )

    with client.websocket_connect(WS_URL) as ws:
        ws.send_json({"token": token})
        ws.receive_json()
        ws.send_json({"question": "will fail"})
        events = _drain(ws)

    assert events[-1]["kind"] == "error"
    assert "upstream overloaded" in events[-1]["message"]
    assert sync(get_conversation_store().history_length(1)) == 0


def test_exceeding_max_turns_streams_a_forced_final_answer(
    client: TestClient, token: str, mock_anthropic, fake_mcp
):
    fake_mcp(tool_results={"search_policies": "policy text"})
    mock_anthropic.messages.create.side_effect = [
        *[tool_use_response("search_policies", {"query": "q"}, tool_id=f"toolu_{i}")
          for i in range(5)],
        text_response("Forced wrap-up from gathered tool results."),
    ]

    with client.websocket_connect(WS_URL) as ws:
        ws.send_json({"token": token})
        ws.receive_json()
        ws.send_json({"question": "loop forever"})
        events = _drain(ws)

    assert events[-1]["kind"] == "completed"
    assert events[-1]["answer"] == "Forced wrap-up from gathered tool results."
    assert events[-1]["history_length"] == 2
    assert any(e["kind"] == "turn_started" and e["turn"] == 6 for e in events)
