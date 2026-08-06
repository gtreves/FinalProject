"""Unit tests for `src.api.routers.agent_router` (the `/ask` endpoint).

All external dependencies are mocked/faked:
  * The Anthropic client (`get_anthropic_client`) is replaced with an async mock,
    so no real request ever reaches the Claude API.
  * `McpToolClient` is replaced with an in-memory `FakeMcpToolClient`, so no
    real MCP/network call is made either.

Only the FastAPI request/response plumbing, the tool-use loop, and the error
handling in `agent_router.py` are under test.
"""

from __future__ import annotations

import anthropic
import httpx
import pytest

from src.api.routers import agent_router
from tests.agent_fakes import ASK_URL, text_response as _text_response
from tests.agent_fakes import tool_use_response as _tool_use_response

# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #


def test_ask_returns_direct_answer_without_tool_use(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp()
    mock_anthropic.messages.create.return_value = _text_response(
        "You can return items within 30 days of delivery."
    )

    response = client.post(ASK_URL, json={"question": "What is your return policy?"})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "You can return items within 30 days of delivery."
    assert body["model"] == agent_router.ANTHROPIC_MODEL
    assert body["tool_calls"] == []
    mock_anthropic.messages.create.assert_called_once()


def test_ask_runs_single_tool_call_then_answers(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp(tool_results={"search_policies": "Refunds are issued within 5 business days."})
    mock_anthropic.messages.create.side_effect = [
        _tool_use_response("search_policies", {"query": "refund timing"}),
        _text_response("Refunds are issued within 5 business days."),
    ]

    response = client.post(ASK_URL, json={"question": "When will I get my refund?"})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "Refunds are issued within 5 business days."
    assert len(body["tool_calls"]) == 1
    assert body["tool_calls"][0]["name"] == "search_policies"
    assert body["tool_calls"][0]["input"] == {"query": "refund timing"}
    assert body["tool_calls"][0]["output_preview"] == "Refunds are issued within 5 business days."
    assert mock_anthropic.messages.create.call_count == 2

    fake_client = fake_mcp.created[0]
    assert fake_client.calls == [("search_policies", {"query": "refund timing"})]
    assert fake_client.access_token == auth_override["access_token"]


def test_ask_injects_top_k_into_search_policies_when_missing(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp(tool_results={"search_policies": "policy text"})
    mock_anthropic.messages.create.side_effect = [
        _tool_use_response("search_policies", {"query": "shipping"}),
        _text_response("Shipping usually takes 3-5 days."),
    ]

    response = client.post(ASK_URL, json={"question": "How long is shipping?", "top_k": 5})

    assert response.status_code == 200
    fake_client = fake_mcp.created[0]
    assert fake_client.calls == [("search_policies", {"query": "shipping", "top_k": 5})]


def test_ask_does_not_override_explicit_top_k(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp(tool_results={"search_policies": "policy text"})
    mock_anthropic.messages.create.side_effect = [
        _tool_use_response("search_policies", {"query": "shipping", "top_k": 1}),
        _text_response("answer"),
    ]

    response = client.post(ASK_URL, json={"question": "How long is shipping?", "top_k": 5})

    assert response.status_code == 200
    fake_client = fake_mcp.created[0]
    assert fake_client.calls == [("search_policies", {"query": "shipping", "top_k": 1})]


def test_ask_does_not_inject_top_k_for_other_tools(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp(tool_results={"get_orders": "[]"})
    mock_anthropic.messages.create.side_effect = [
        _tool_use_response("get_orders", {"status": "shipped"}),
        _text_response("You have no shipped orders."),
    ]

    response = client.post(ASK_URL, json={"question": "Where are my orders?", "top_k": 5})

    assert response.status_code == 200
    fake_client = fake_mcp.created[0]
    assert fake_client.calls == [("get_orders", {"status": "shipped"})]


def test_ask_truncates_tool_output_preview_to_500_chars(client, auth_override, mock_anthropic, fake_mcp):
    long_output = "x" * 1000
    fake_mcp(tool_results={"search_policies": long_output})
    mock_anthropic.messages.create.side_effect = [
        _tool_use_response("search_policies", {"query": "warranty"}),
        _text_response("Warranty info"),
    ]

    response = client.post(ASK_URL, json={"question": "warranty?"})

    assert response.status_code == 200
    preview = response.json()["tool_calls"][0]["output_preview"]
    assert preview == "x" * 500


def test_ask_runs_multiple_tool_turns(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp(
        tool_results={
            "get_orders": '[{"id": 1}]',
            "search_policies": "Standard shipping takes 5 days.",
        }
    )
    mock_anthropic.messages.create.side_effect = [
        _tool_use_response("get_orders", {}, tool_id="toolu_1"),
        _tool_use_response("search_policies", {"query": "shipping time"}, tool_id="toolu_2"),
        _text_response("Order 1 should ship within 5 days."),
    ]

    response = client.post(ASK_URL, json={"question": "When will order 1 ship?"})

    assert response.status_code == 200
    body = response.json()
    assert [call["name"] for call in body["tool_calls"]] == ["get_orders", "search_policies"]
    assert mock_anthropic.messages.create.call_count == 3


# --------------------------------------------------------------------------- #
# Thinking trace (`steps`) consumed by the web UI's debug panel
# --------------------------------------------------------------------------- #


def test_ask_trace_is_empty_when_no_tools_are_used(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp(tools=[{"name": "search_policies", "description": "", "input_schema": {}}])
    mock_anthropic.messages.create.return_value = _text_response("Direct answer.")

    response = client.post(ASK_URL, json={"question": "hi"})

    assert response.status_code == 200
    body = response.json()
    assert body["steps"] == []
    assert body["available_tools"] == ["search_policies"]
    assert body["elapsed_ms"] >= 0


def test_ask_trace_records_reasoning_and_full_tool_output(client, auth_override, mock_anthropic, fake_mcp):
    long_output = "y" * 900
    fake_mcp(tool_results={"search_policies": long_output})
    mock_anthropic.messages.create.side_effect = [
        _tool_use_response(
            "search_policies",
            {"query": "warranty"},
            text="Let me check the warranty policy.",
        ),
        _text_response("Warranty lasts one year."),
    ]

    response = client.post(ASK_URL, json={"question": "warranty?"})

    assert response.status_code == 200
    steps = response.json()["steps"]
    assert [step["kind"] for step in steps] == ["reasoning", "tool_call"]

    assert steps[0] == {
        "kind": "reasoning",
        "turn": 1,
        "text": "Let me check the warranty policy.",
    }

    tool_step = steps[1]
    assert tool_step["turn"] == 1
    assert tool_step["name"] == "search_policies"
    assert tool_step["input"] == {"query": "warranty"}
    assert tool_step["output"] == long_output, "the trace keeps the untruncated output"
    assert tool_step["duration_ms"] >= 0


def test_ask_trace_numbers_turns_across_multiple_tool_rounds(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp(tool_results={"get_orders": "[]", "search_policies": "policy"})
    mock_anthropic.messages.create.side_effect = [
        _tool_use_response("get_orders", {}, tool_id="toolu_1"),
        _tool_use_response("search_policies", {"query": "shipping"}, tool_id="toolu_2"),
        _text_response("done"),
    ]

    response = client.post(ASK_URL, json={"question": "When does order 1 ship?"})

    assert response.status_code == 200
    steps = response.json()["steps"]
    assert [(step["turn"], step["name"]) for step in steps] == [
        (1, "get_orders"),
        (2, "search_policies"),
    ]


# --------------------------------------------------------------------------- #
# Error handling
# --------------------------------------------------------------------------- #


def test_ask_forces_final_answer_when_max_turns_exceeded(
    client, auth_override, mock_anthropic, fake_mcp
):
    fake_mcp(tool_results={"search_policies": "policy text"})
    mock_anthropic.messages.create.side_effect = [
        *[_tool_use_response("search_policies", {"query": "q"}, tool_id=f"toolu_{i}")
          for i in range(5)],
        _text_response("Here is what I found after several lookups."),
    ]

    response = client.post(ASK_URL, json={"question": "loop forever"})

    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "Here is what I found after several lookups."
    assert body["history_length"] == 2
    # Five tool-use turns, then one tool-less synthesis call.
    assert mock_anthropic.messages.create.call_count == 6
    final_kwargs = mock_anthropic.messages.create.call_args_list[-1].kwargs
    assert "tools" not in final_kwargs or final_kwargs.get("tools") in (None, [])


def test_ask_returns_502_on_anthropic_api_error(client, auth_override, mock_anthropic, fake_mcp):
    fake_mcp()
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    mock_anthropic.messages.create.side_effect = anthropic.APIError(
        "upstream overloaded", request=request, body=None
    )

    response = client.post(ASK_URL, json={"question": "hello"})

    assert response.status_code == 502
    assert "upstream overloaded" in response.json()["detail"]


def test_ask_returns_500_when_api_key_missing(client, auth_override, fake_mcp, monkeypatch):
    fake_mcp()
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    response = client.post(ASK_URL, json={"question": "hello"})

    assert response.status_code == 500
    assert "ANTHROPIC_API_KEY" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# Authentication
# --------------------------------------------------------------------------- #


def test_ask_without_credentials_returns_401(client):
    response = client.post(ASK_URL, json={"question": "hello"})
    assert response.status_code == 401


def test_ask_with_malformed_token_returns_401(client):
    response = client.post(
        ASK_URL,
        json={"question": "hello"},
        headers={"Authorization": "Bearer not-a-real-jwt"},
    )
    assert response.status_code == 401


def test_ask_with_valid_token_reaches_agent(client, mock_anthropic, fake_mcp, auth_headers):
    """End-to-end through the real JWT decode path (LLM/MCP still mocked)."""
    fake_mcp()
    mock_anthropic.messages.create.return_value = _text_response("hi there")

    response = client.post(ASK_URL, json={"question": "hello"}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["answer"] == "hi there"


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


def test_ask_rejects_empty_question(client, auth_override):
    response = client.post(ASK_URL, json={"question": ""})
    assert response.status_code == 422


def test_ask_requires_question_field(client, auth_override):
    response = client.post(ASK_URL, json={})
    assert response.status_code == 422


@pytest.mark.parametrize("top_k", [0, 11, -1])
def test_ask_rejects_top_k_out_of_range(client, auth_override, top_k):
    response = client.post(ASK_URL, json={"question": "hi", "top_k": top_k})
    assert response.status_code == 422
