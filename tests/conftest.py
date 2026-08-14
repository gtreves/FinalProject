"""Shared pytest fixtures for the FastAPI test suite.

Sets deterministic env vars *before* importing any `src` module, since
`src.config` reads them (and raises) at import time.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# `load_dotenv` (called on import of src.config) never overrides variables
# that are already set, so pinning these here keeps tests deterministic and
# independent of whatever a local `.env` contains.
os.environ.setdefault("JWT_SECRET", "unit-test-jwt-secret-that-is-at-least-32-bytes-long")
os.environ.setdefault("ANTHROPIC_API_KEY", "unit-test-anthropic-key")
# Tests use an isolated in-memory store; production default is sqlite.
os.environ["CONVERSATION_MEMORY_BACKEND"] = "memory"
# Keep login tests fast; rate-limit and padding behaviour are covered explicitly.
os.environ.setdefault("LOGIN_MIN_DURATION_MS", "0")
os.environ.setdefault("LOGIN_RATE_LIMIT_REQUESTS", "1000")
# Instant retries so LLM backoff never slows the suite.
os.environ.setdefault("LLM_RETRY_BASE_DELAY_SECONDS", "0")

from fastapi.testclient import TestClient  # noqa: E402

from src.api.deps import AuthenticatedCustomer, get_authenticated_customer  # noqa: E402
from src.api.main import app  # noqa: E402
from src.api.mcp_client import invalidate_tools_cache  # noqa: E402
from src.api.routers.auth_router import reset_login_rate_limiter_for_tests  # noqa: E402
from src.auth.security import create_access_token  # noqa: E402
from src.memory import reset_conversation_store_for_tests  # noqa: E402

pytest_plugins = ["tests.agent_fakes"]

TEST_CUSTOMER: AuthenticatedCustomer = {
    "customer_id": 1,
    "email": "jane@example.com",
    "access_token": "fake-mcp-access-token",
}


@pytest.fixture(autouse=True)
def _reset_conversation_memory():
    """Each test gets a fresh in-memory conversation store."""
    reset_conversation_store_for_tests()
    yield
    reset_conversation_store_for_tests()


@pytest.fixture(autouse=True)
def _reset_login_limiter_and_tools_cache():
    reset_login_rate_limiter_for_tests()
    invalidate_tools_cache()
    yield
    reset_login_rate_limiter_for_tests()
    invalidate_tools_cache()


@pytest.fixture
def client() -> TestClient:
    """A FastAPI TestClient bound to the real app (no live server, no network)."""
    return TestClient(app)


@pytest.fixture
def auth_override():
    """Bypass real JWT verification and inject a fixed authenticated customer.

    Overriding the dependency function replaces its entire sub-dependency tree,
    so the request does not need a real (or any) Authorization header.
    """
    app.dependency_overrides[get_authenticated_customer] = lambda: TEST_CUSTOMER
    yield TEST_CUSTOMER
    app.dependency_overrides.pop(get_authenticated_customer, None)


@pytest.fixture
def auth_headers() -> dict[str, str]:
    """A real, validly-signed bearer token for tests that exercise the real auth path."""
    token = create_access_token(customer_id=1, email="jane@example.com")
    return {"Authorization": f"Bearer {token}"}
