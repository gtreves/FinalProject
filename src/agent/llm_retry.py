"""Retry wrapper for Anthropic LLM calls.

The Anthropic client is constructed with `max_retries=0` so retries are owned
here and can be unit-tested without going through the SDK's HTTP layer.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

import anthropic

from src import config

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Status codes Anthropic (and typical HTTP APIs) treat as worth another try.
RETRYABLE_STATUS_CODES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})


def is_retryable_llm_error(exc: BaseException) -> bool:
    """True for transient Anthropic failures; False for caller/auth errors."""
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code in RETRYABLE_STATUS_CODES
    return isinstance(exc, anthropic.APIConnectionError)


def retry_delay_seconds(failed_attempt: int) -> float:
    """Exponential backoff after `failed_attempt` (0-based)."""
    base = config.LLM_RETRY_BASE_DELAY_SECONDS
    if base <= 0:
        return 0.0
    return min(8.0, base * (2**failed_attempt))


async def call_llm_with_retry(
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> T:
    """Run `operation` and retry on transient LLM errors.

    `max_retries` is the number of retries after the first attempt (default
    `LLM_MAX_RETRIES`, which is 3 — so 4 attempts in total).
    """
    retries = config.LLM_MAX_RETRIES if max_retries is None else max_retries
    if retries < 0:
        retries = 0
    sleeper = sleep if sleep is not None else asyncio.sleep
    attempts = retries + 1

    for attempt in range(attempts):
        try:
            return await operation()
        except Exception as exc:
            last_attempt = attempt >= retries
            if last_attempt or not is_retryable_llm_error(exc):
                raise
            delay = retry_delay_seconds(attempt)
            logger.warning(
                "LLM call failed (attempt %s/%s): %s; retrying in %.1fs",
                attempt + 1,
                attempts,
                exc,
                delay,
            )
            await sleeper(delay)
    raise RuntimeError("LLM retry loop exited without a result.")  # pragma: no cover
