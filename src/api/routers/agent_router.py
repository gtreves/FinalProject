"""Request/response endpoint for the agent. See `ws_router` for the streaming one."""

from __future__ import annotations

from typing import Any

import anthropic
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.agent.events import AgentStep
from src.agent.loop import AgentError, customer_memory_lock, run_agent_to_completion
from src.api.deps import AuthenticatedCustomer, get_authenticated_customer
from src.config import ANTHROPIC_MODEL, DEFAULT_TOP_K
from src.memory import get_conversation_store

router = APIRouter(tags=["agent"])


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, description="Customer support question.")
    top_k: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description=f"Optional override for retrieved policy count (default {DEFAULT_TOP_K}).",
    )
    reset: bool = Field(
        default=False,
        description="If true, clear this customer's conversation memory before answering.",
    )


class AskResponse(BaseModel):
    answer: str
    model: str
    tool_calls: list[dict[str, Any]]
    steps: list[AgentStep] = Field(
        default_factory=list,
        description="Ordered trace of the agent's intermediate steps, for debugging.",
    )
    available_tools: list[str] = Field(default_factory=list)
    elapsed_ms: int = 0
    history_length: int = Field(
        default=0,
        description="Number of conversation messages retained after this turn.",
    )
    blocked: bool = Field(
        default=False,
        description=(
            "True when a guardrail refused the question or redacted the answer. "
            "Guardrailed turns are not written to conversation memory."
        ),
    )


class ClearConversationResponse(BaseModel):
    cleared: bool = True
    history_length: int = 0


@router.post("/ask", response_model=AskResponse)
async def ask(
    request: AskRequest,
    auth: AuthenticatedCustomer = Depends(get_authenticated_customer),
) -> AskResponse:
    """Ask the support agent; tools are resolved dynamically from the MCP server."""
    try:
        completed = await run_agent_to_completion(
            auth["access_token"],
            auth["customer_id"],
            request.question,
            top_k=request.top_k,
            reset=request.reset,
        )
    except anthropic.APIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except AgentError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return AskResponse(**completed.model_dump(exclude={"kind"}))


@router.delete("/conversation", response_model=ClearConversationResponse)
async def clear_conversation(
    auth: AuthenticatedCustomer = Depends(get_authenticated_customer),
) -> ClearConversationResponse:
    """Clear conversation memory for the authenticated customer."""
    store = get_conversation_store()
    # Same lock the agent holds across read → answer → append, so a clear cannot
    # land between those steps and leave a just-finished turn reappearing.
    async with customer_memory_lock(auth["customer_id"]):
        await store.clear(auth["customer_id"])
    return ClearConversationResponse(cleared=True, history_length=0)


__all__ = [
    "ANTHROPIC_MODEL",
    "AskRequest",
    "AskResponse",
    "ClearConversationResponse",
    "router",
]
