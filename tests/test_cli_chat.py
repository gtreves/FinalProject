"""Unit tests for the support-agent CLI client."""

from __future__ import annotations

import io
from unittest.mock import MagicMock

import httpx
import pytest

from src.cli.chat import (
    CliError,
    Session,
    SupportApiClient,
    format_thinking,
    handle_command,
    run_repl,
)


def _transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def test_login_returns_session():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/auth/login"
        return httpx.Response(
            200,
            json={
                "access_token": "tok",
                "email": "m.chen@email.com",
                "customer_id": 3,
            },
        )

    with SupportApiClient("http://test", timeout=5.0) as client:
        client._http = httpx.Client(
            base_url="http://test",
            transport=_transport(handler),
            timeout=5.0,
        )
        session = client.login("m.chen@email.com")

    assert session.token == "tok"
    assert session.email == "m.chen@email.com"
    assert session.customer_id == 3


def test_ask_sends_bearer_and_question():
    import json

    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={"answer": "Ships in 3 days.", "tool_calls": [], "steps": []},
        )

    session = Session(token="abc", email="a@b.com", customer_id=1)
    with SupportApiClient("http://test") as client:
        client._http = httpx.Client(
            base_url="http://test",
            transport=_transport(handler),
        )
        data = client.ask(session, "How long is shipping?")

    assert seen["auth"] == "Bearer abc"
    assert seen["body"] == {"question": "How long is shipping?", "reset": False}
    assert data["answer"] == "Ships in 3 days."


def test_login_maps_api_error_detail():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "Unknown or inactive customer email."})

    with SupportApiClient("http://test") as client:
        client._http = httpx.Client(
            base_url="http://test",
            transport=_transport(handler),
        )
        with pytest.raises(CliError, match="Unknown or inactive"):
            client.login("nobody@email.com")


def test_unreachable_api_raises_cli_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with SupportApiClient("http://test") as client:
        client._http = httpx.Client(
            base_url="http://test",
            transport=_transport(handler),
        )
        with pytest.raises(CliError, match="Cannot reach the API"):
            client.health()


def test_handle_clear_and_quit():
    client = MagicMock()
    session = Session(token="t", email="a@b.com", customer_id=1)
    out = io.StringIO()

    assert handle_command("/clear", client, session, out) is True
    client.clear_conversation.assert_called_once_with(session)
    assert "cleared" in out.getvalue().lower()

    out = io.StringIO()
    assert handle_command("/quit", client, session, out) is False
    assert "Bye" in out.getvalue()


def test_handle_thinking_toggles():
    client = MagicMock()
    session = Session(token="t", email="a@b.com", customer_id=1, show_thinking=False)
    out = io.StringIO()

    assert handle_command("/thinking", client, session, out) is True
    assert session.show_thinking is True
    assert "on" in out.getvalue()


def test_format_thinking_includes_tool_and_reasoning():
    text = format_thinking(
        {
            "steps": [
                {"kind": "reasoning", "text": "Looking up orders."},
                {
                    "kind": "tool_call",
                    "name": "list_my_orders",
                    "duration_ms": 12,
                    "output": "[]",
                },
            ]
        }
    )
    assert "[think] Looking up orders." in text
    assert "[tool] list_my_orders (12 ms)" in text


def test_repl_asks_and_prints_answer():
    client = MagicMock()
    client.ask.return_value = {
        "answer": "Your order shipped.",
        "tool_calls": [],
        "steps": [],
    }
    session = Session(token="t", email="a@b.com", customer_id=1)
    stdin = io.StringIO("Where is my order?\n/quit\n")
    stdout = io.StringIO()

    code = run_repl(client, session, stdin=stdin, stdout=stdout)

    assert code == 0
    client.ask.assert_called_once_with(session, "Where is my order?")
    assert "Your order shipped." in stdout.getvalue()
    assert "Bye." in stdout.getvalue()
