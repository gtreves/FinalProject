"""FastAPI dependencies."""

from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from typing_extensions import TypedDict

from src.auth.security import decode_access_token

_bearer = HTTPBearer()


class AuthenticatedCustomer(TypedDict):
    customer_id: int
    email: str
    access_token: str


def get_authenticated_customer(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
) -> AuthenticatedCustomer:
    try:
        payload = decode_access_token(credentials.credentials)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    try:
        customer_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is missing customer identity.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    email = str(payload.get("email", ""))
    return AuthenticatedCustomer(
        customer_id=customer_id,
        email=email,
        access_token=credentials.credentials,
    )


def get_current_customer(
    auth: AuthenticatedCustomer = Depends(get_authenticated_customer),
) -> dict[str, int | str]:
    return {"customer_id": auth["customer_id"], "email": auth["email"]}
