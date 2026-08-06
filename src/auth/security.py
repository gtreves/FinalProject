"""JWT creation and validation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt

from src.config import JWT_AUDIENCE, JWT_EXPIRE_MINUTES, JWT_ISSUER, JWT_SECRET


def create_access_token(customer_id: int, email: str) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(customer_id),
        "email": email,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(minutes=JWT_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def decode_access_token(token: str) -> dict:
    return jwt.decode(
        token,
        JWT_SECRET,
        algorithms=["HS256"],
        issuer=JWT_ISSUER,
        audience=JWT_AUDIENCE,
    )
