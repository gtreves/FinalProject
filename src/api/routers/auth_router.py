"""Email-only login endpoint.

Passwordless login by email is a deliberate simplification for this project —
not a production auth design. The mitigations here are a per-IP rate limit and
a minimum response duration so unknown and known emails are harder to tell
apart by timing, and so the endpoint cannot be used as an unbounded Haiku
spend path.
"""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, HTTPException, Request, status

from src.auth.rate_limit import SlidingWindowRateLimiter
from src.auth.schemas import LoginRequest, TokenResponse
from src.auth.security import create_access_token
from src.config import (
    LOGIN_MIN_DURATION_MS,
    LOGIN_RATE_LIMIT_REQUESTS,
    LOGIN_RATE_LIMIT_WINDOW_SECONDS,
)
from src.db.store import find_customer_by_email

router = APIRouter(prefix="/auth", tags=["auth"])

# Shared failure message for unknown and inactive emails — same shape either way.
_LOGIN_FAILURE_DETAIL = "Unknown or inactive customer email."

_login_limiter = SlidingWindowRateLimiter(
    max_requests=LOGIN_RATE_LIMIT_REQUESTS,
    window_seconds=LOGIN_RATE_LIMIT_WINDOW_SECONDS,
)


def reset_login_rate_limiter_for_tests() -> None:
    _login_limiter.reset()


def _client_ip(request: Request) -> str:
    if request.client is None:
        return "unknown"
    return request.client.host or "unknown"


async def _pad_to_min_duration(started: float) -> None:
    remaining = (LOGIN_MIN_DURATION_MS / 1000.0) - (time.perf_counter() - started)
    if remaining > 0:
        await asyncio.sleep(remaining)


@router.post("/login", response_model=TokenResponse)
async def login(request: LoginRequest, http_request: Request) -> TokenResponse:
    started = time.perf_counter()
    ip = _client_ip(http_request)

    if not _login_limiter.allow(ip):
        await _pad_to_min_duration(started)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Try again later.",
        )

    try:
        customer = find_customer_by_email(request.email)
        if customer is None or not customer.get("is_active"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=_LOGIN_FAILURE_DETAIL,
            )

        token = create_access_token(customer["id"], customer["email"])
        response = TokenResponse(
            access_token=token,
            customer_id=customer["id"],
            email=customer["email"],
        )
    except HTTPException:
        await _pad_to_min_duration(started)
        raise

    await _pad_to_min_duration(started)
    return response
