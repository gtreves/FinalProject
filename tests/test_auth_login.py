"""Login: email-only demo auth with rate limiting and uniform failure shape."""

from __future__ import annotations

import time

import pytest

from src.api.routers import auth_router
from src.auth.rate_limit import SlidingWindowRateLimiter


LOGIN_URL = "/auth/login"
KNOWN_EMAIL = "emma.j@email.com"


def test_login_success_returns_token(client):
    response = client.post(LOGIN_URL, json={"email": KNOWN_EMAIL})

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["email"] == KNOWN_EMAIL
    assert body["customer_id"] == 1
    assert isinstance(body["access_token"], str) and body["access_token"]


def test_unknown_and_inactive_share_the_same_failure_shape(client, monkeypatch):
    unknown = client.post(LOGIN_URL, json={"email": "nobody@example.com"})
    assert unknown.status_code == 401
    assert unknown.json() == {"detail": auth_router._LOGIN_FAILURE_DETAIL}

    monkeypatch.setattr(
        auth_router,
        "find_customer_by_email",
        lambda email: {"id": 99, "email": email, "is_active": 0},
    )
    inactive = client.post(LOGIN_URL, json={"email": "inactive@example.com"})
    assert inactive.status_code == 401
    assert inactive.json() == unknown.json()


def test_login_is_rate_limited_per_ip(client, monkeypatch):
    limiter = SlidingWindowRateLimiter(max_requests=3, window_seconds=60.0)
    monkeypatch.setattr(auth_router, "_login_limiter", limiter)

    for _ in range(3):
        assert client.post(LOGIN_URL, json={"email": "nobody@example.com"}).status_code == 401

    blocked = client.post(LOGIN_URL, json={"email": KNOWN_EMAIL})
    assert blocked.status_code == 429
    assert blocked.json() == {"detail": "Too many login attempts. Try again later."}


def test_login_pads_success_and_failure_to_min_duration(client, monkeypatch):
    monkeypatch.setattr(auth_router, "LOGIN_MIN_DURATION_MS", 80)

    started = time.perf_counter()
    fail = client.post(LOGIN_URL, json={"email": "nobody@example.com"})
    fail_ms = (time.perf_counter() - started) * 1000
    assert fail.status_code == 401
    assert fail_ms >= 70

    started = time.perf_counter()
    ok = client.post(LOGIN_URL, json={"email": KNOWN_EMAIL})
    ok_ms = (time.perf_counter() - started) * 1000
    assert ok.status_code == 200
    assert ok_ms >= 70


def test_sliding_window_rate_limiter_allows_after_window():
    limiter = SlidingWindowRateLimiter(max_requests=1, window_seconds=0.05)
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is False
    time.sleep(0.06)
    assert limiter.allow("ip") is True
