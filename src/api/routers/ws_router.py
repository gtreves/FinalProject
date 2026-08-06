"""Streaming chat transport.

Browsers cannot set an `Authorization` header on a WebSocket, so the client
authenticates by sending `{"token": "<jwt>"}` as its first frame. Every frame
after that is a question, and the agent's progress is streamed back one event
per frame.
"""

from __future__ import annotations

import logging
from typing import Any

import anthropic
import jwt
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from src.agent.loop import AgentError, run_agent
from src.auth.security import decode_access_token
from src.config import ANTHROPIC_MODEL

router = APIRouter(tags=["agent"])
logger = logging.getLogger(__name__)

# 4000-4999 is the range reserved for application-defined close codes.
WS_UNAUTHORIZED = 4401
WS_BAD_FRAME = 4400

MAX_QUESTION_CHARS = 4000


def _customer_id_from(token: str) -> int:
    """Verify the JWT and return its subject, or raise."""
    payload = decode_access_token(token)
    return int(payload["sub"])


def _error(message: str) -> dict[str, str]:
    return {"kind": "error", "message": message}


def _coerce_top_k(value: Any) -> int | None:
    """Mirror the `ge=1, le=10` bound that Pydantic enforces on `POST /ask`."""
    if value is None:
        return None
    try:
        top_k = int(value)
    except (TypeError, ValueError):
        return None
    return top_k if 1 <= top_k <= 10 else None


@router.websocket("/ws/chat")
async def chat(websocket: WebSocket) -> None:
    await websocket.accept()

    try:
        handshake = await websocket.receive_json()
    except (WebSocketDisconnect, ValueError):
        return

    token = handshake.get("token", "") if isinstance(handshake, dict) else ""
    try:
        customer_id = _customer_id_from(str(token))
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        await websocket.close(code=WS_UNAUTHORIZED, reason="Invalid or expired token.")
        return

    await websocket.send_json(
        {"kind": "ready", "customer_id": customer_id, "model": ANTHROPIC_MODEL}
    )

    try:
        while True:
            frame = await websocket.receive_json()
            await _answer(websocket, str(token), customer_id, frame)
    except WebSocketDisconnect:
        return
    except ValueError:
        await websocket.close(code=WS_BAD_FRAME, reason="Frames must be JSON objects.")


async def _answer(
    websocket: WebSocket,
    token: str,
    customer_id: int,
    frame: Any,
) -> None:
    """Run one question and stream its events, converting failures into error frames."""
    if not isinstance(frame, dict):
        await websocket.send_json(_error("Expected a JSON object."))
        return

    question = str(frame.get("question") or "").strip()
    if not question:
        await websocket.send_json(_error("A non-empty question is required."))
        return
    if len(question) > MAX_QUESTION_CHARS:
        await websocket.send_json(
            _error(f"Questions are limited to {MAX_QUESTION_CHARS} characters.")
        )
        return

    # Re-check on every question so an expired token cannot ride a long-lived socket.
    try:
        _customer_id_from(token)
    except jwt.PyJWTError:
        await websocket.close(code=WS_UNAUTHORIZED, reason="Session expired.")
        return

    try:
        async for event in run_agent(
            token,
            customer_id,
            question,
            top_k=_coerce_top_k(frame.get("top_k")),
            reset=bool(frame.get("reset")),
        ):
            await websocket.send_json(event.model_dump())
    except WebSocketDisconnect:
        raise
    except anthropic.APIError as exc:
        await websocket.send_json(_error(f"The language model is unavailable: {exc}"))
    except AgentError as exc:
        await websocket.send_json(_error(str(exc)))
    except Exception:
        logger.exception("Agent failed while streaming to customer %s", customer_id)
        await websocket.send_json(_error("The agent failed unexpectedly. Please try again."))
