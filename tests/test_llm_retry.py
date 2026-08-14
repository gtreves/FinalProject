"""Unit tests for Anthropic LLM retries (`src.agent.llm_retry` + agent loop)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import anthropic
import httpx
import pytest

from src import config
from src.agent.llm_retry import (
    call_llm_with_retry,
    is_retryable_llm_error,
    retry_delay_seconds,
)
from tests.agent_fakes import ASK_URL, text_response, tool_use_response


def _request() -> httpx.Request:
    return httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def _status_error(
    cls: type[anthropic.APIStatusError],
    status: int,
    message: str = "transient",
) -> anthropic.APIStatusError:
    return cls(message, response=httpx.Response(status, request=_request()), body=None)


def _rate_limit() -> anthropic.RateLimitError:
    return _status_error(anthropic.RateLimitError, 429, "rate limited")


def _server_error() -> anthropic.InternalServerError:
    return _status_error(anthropic.InternalServerError, 500, "internal")


def _auth_error() -> anthropic.AuthenticationError:
    return _status_error(anthropic.AuthenticationError, 401, "bad api key")


# --------------------------------------------------------------------------- #
# Classification and backoff
# --------------------------------------------------------------------------- #


def test_default_max_retries_is_three():
    assert config.LLM_MAX_RETRIES == 3


@pytest.mark.parametrize(
    "exc",
    [
        _rate_limit(),
        _server_error(),
        _status_error(anthropic.APIStatusError, 502, "bad gateway"),
        _status_error(anthropic.APIStatusError, 529, "overloaded"),
        anthropic.APITimeoutError(request=_request()),
        anthropic.APIConnectionError(message="reset", request=_request()),
    ],
)
def test_transient_errors_are_retryable(exc):
    assert is_retryable_llm_error(exc) is True


@pytest.mark.parametrize(
    "exc",
    [
        _auth_error(),
        _status_error(anthropic.BadRequestError, 400, "bad request"),
        anthropic.APIError("upstream overloaded", request=_request(), body=None),
        ValueError("not an anthropic error"),
    ],
)
def test_non_transient_errors_are_not_retryable(exc):
    assert is_retryable_llm_error(exc) is False


def test_retry_delay_is_exponential(monkeypatch):
    monkeypatch.setattr(config, "LLM_RETRY_BASE_DELAY_SECONDS", 0.5)
    assert retry_delay_seconds(0) == 0.5
    assert retry_delay_seconds(1) == 1.0
    assert retry_delay_seconds(2) == 2.0
    assert retry_delay_seconds(5) == 8.0  # capped


def test_retry_delay_is_zero_when_base_is_zero(monkeypatch):
    monkeypatch.setattr(config, "LLM_RETRY_BASE_DELAY_SECONDS", 0.0)
    assert retry_delay_seconds(0) == 0.0
    assert retry_delay_seconds(3) == 0.0


# --------------------------------------------------------------------------- #
# call_llm_with_retry
# --------------------------------------------------------------------------- #


async def test_retry_succeeds_on_first_attempt_without_sleeping():
    operation = AsyncMock(return_value="ok")
    sleep = AsyncMock()

    result = await call_llm_with_retry(operation, max_retries=3, sleep=sleep)

    assert result == "ok"
    assert operation.await_count == 1
    sleep.assert_not_awaited()


async def test_retry_recovers_after_transient_failures():
    operation = AsyncMock(side_effect=[_rate_limit(), _server_error(), "recovered"])
    sleep = AsyncMock()

    result = await call_llm_with_retry(operation, max_retries=3, sleep=sleep)

    assert result == "recovered"
    assert operation.await_count == 3
    assert sleep.await_count == 2


async def test_retry_succeeds_on_last_allowed_attempt():
    """Default of 3 retries means 4 attempts; the 4th may still succeed."""
    operation = AsyncMock(
        side_effect=[_rate_limit(), _rate_limit(), _rate_limit(), "barely"]
    )
    sleep = AsyncMock()

    result = await call_llm_with_retry(operation, max_retries=3, sleep=sleep)

    assert result == "barely"
    assert operation.await_count == 4
    assert sleep.await_count == 3


async def test_retry_raises_after_retries_are_exhausted():
    operation = AsyncMock(side_effect=_rate_limit())
    sleep = AsyncMock()

    with pytest.raises(anthropic.RateLimitError, match="rate limited"):
        await call_llm_with_retry(operation, max_retries=3, sleep=sleep)

    assert operation.await_count == 4
    assert sleep.await_count == 3


async def test_non_retryable_error_is_raised_immediately():
    operation = AsyncMock(side_effect=_auth_error())
    sleep = AsyncMock()

    with pytest.raises(anthropic.AuthenticationError, match="bad api key"):
        await call_llm_with_retry(operation, max_retries=3, sleep=sleep)

    assert operation.await_count == 1
    sleep.assert_not_awaited()


async def test_custom_max_retries_is_honored():
    operation = AsyncMock(side_effect=_rate_limit())
    sleep = AsyncMock()

    with pytest.raises(anthropic.RateLimitError):
        await call_llm_with_retry(operation, max_retries=1, sleep=sleep)

    assert operation.await_count == 2
    assert sleep.await_count == 1


async def test_default_retry_count_comes_from_config(monkeypatch):
    monkeypatch.setattr(config, "LLM_MAX_RETRIES", 2)
    operation = AsyncMock(side_effect=_rate_limit())
    sleep = AsyncMock()

    with pytest.raises(anthropic.RateLimitError):
        await call_llm_with_retry(operation, sleep=sleep)

    assert operation.await_count == 3


async def test_backoff_delays_passed_to_sleep(monkeypatch):
    monkeypatch.setattr(config, "LLM_RETRY_BASE_DELAY_SECONDS", 0.5)
    operation = AsyncMock(side_effect=_rate_limit())
    sleep = AsyncMock()

    with pytest.raises(anthropic.RateLimitError):
        await call_llm_with_retry(operation, max_retries=3, sleep=sleep)

    assert [call.args[0] for call in sleep.await_args_list] == [0.5, 1.0, 2.0]


# --------------------------------------------------------------------------- #
# Agent loop /ask integration
# --------------------------------------------------------------------------- #


def test_ask_retries_transient_llm_error_then_answers(
    client, auth_override, mock_anthropic, fake_mcp
):
    fake_mcp()
    mock_anthropic.messages.create.side_effect = [
        _rate_limit(),
        _server_error(),
        text_response("Returns take 30 days."),
    ]

    response = client.post(ASK_URL, json={"question": "What is the return policy?"})

    assert response.status_code == 200
    assert response.json()["answer"] == "Returns take 30 days."
    assert mock_anthropic.messages.create.call_count == 3


def test_ask_retries_each_llm_call_independently(
    client, auth_override, mock_anthropic, fake_mcp
):
    fake_mcp(tool_results={"search_policies": "Refunds take 5 days."})
    mock_anthropic.messages.create.side_effect = [
        _rate_limit(),
        tool_use_response("search_policies", {"query": "refund"}),
        anthropic.APITimeoutError(request=_request()),
        text_response("Refunds take 5 days."),
    ]

    response = client.post(ASK_URL, json={"question": "When is my refund?"})

    assert response.status_code == 200
    assert response.json()["answer"] == "Refunds take 5 days."
    assert mock_anthropic.messages.create.call_count == 4


def test_ask_returns_502_after_llm_retries_exhausted(
    client, auth_override, mock_anthropic, fake_mcp
):
    fake_mcp()
    mock_anthropic.messages.create.side_effect = _rate_limit()

    response = client.post(ASK_URL, json={"question": "hello"})

    assert response.status_code == 502
    assert "rate limited" in response.json()["detail"]
    assert mock_anthropic.messages.create.call_count == 4


def test_ask_does_not_retry_non_retryable_llm_error(
    client, auth_override, mock_anthropic, fake_mcp
):
    fake_mcp()
    mock_anthropic.messages.create.side_effect = _auth_error()

    response = client.post(ASK_URL, json={"question": "hello"})

    assert response.status_code == 502
    assert mock_anthropic.messages.create.call_count == 1
