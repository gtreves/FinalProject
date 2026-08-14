"""The agentic loop: Claude + MCP tools + conversation memory.

Transport-agnostic on purpose. This module knows nothing about HTTP or
WebSockets — it yields `AgentEvent`s and raises `AgentError`, and each router
adapts that to its own protocol.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anthropic

from src.agent.events import (
    AgentCompleted,
    AgentEvent,
    AgentStep,
    AnswerDelta,
    ReasoningStep,
    ToolCallStarted,
    ToolCallStep,
    ToolsResolved,
    TurnCompleted,
    TurnStarted,
)
from src.agent.guardrails import REDACTED, REFUSAL, check_answer, check_question
from src.agent.llm_retry import call_llm_with_retry
from src.agent.prompts import SYSTEM_PROMPT
from src.api.mcp_client import McpToolClient
from src.config import ANTHROPIC_MODEL
from src.memory import get_conversation_store

logger = logging.getLogger(__name__)

MAX_AGENT_TURNS = 5
MAX_TOKENS = 1024
TOOL_OUTPUT_PREVIEW_CHARS = 500


class AgentError(RuntimeError):
    """The agent could not produce an answer. Routers map this to their own error shape."""


_client: anthropic.AsyncAnthropic | None = None

# One lock per customer, held across the whole read → LLM → append span so two
# concurrent messages from the same person cannot both read the same prior state
# and both append. Different customers never share a lock.
_customer_locks: dict[int, asyncio.Lock] = {}


def _lock_for(customer_id: int) -> asyncio.Lock:
    # Safe on a single-threaded event loop: dict get/set never awaits, so two
    # coroutines cannot interleave mid-creation for the same key.
    lock = _customer_locks.get(customer_id)
    if lock is None:
        lock = asyncio.Lock()
        _customer_locks[customer_id] = lock
    return lock


@asynccontextmanager
async def customer_memory_lock(customer_id: int) -> AsyncIterator[None]:
    """Serialize conversation-memory mutations for one customer.

    Used by the agent loop and by `DELETE /conversation` so a clear cannot slip
    between an in-flight turn's read and its append.
    """
    async with _lock_for(customer_id):
        yield


def get_anthropic_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise AgentError("ANTHROPIC_API_KEY environment variable is not set.")
        # Own retries in `call_llm_with_retry` so they are explicit and testable.
        _client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=0)
    return _client


def _elapsed_ms(since: float) -> int:
    return int((time.perf_counter() - since) * 1000)


async def _read_stream(stream: Any) -> tuple[list[str], Any]:
    """Collect streamed text chunks and the final Message from one LLM call."""
    parts: list[str] = []
    async for chunk in stream.text_stream:
        if chunk:
            parts.append(chunk)
    response = await stream.get_final_message()
    return parts, response


async def _stream_llm(client: Any, **kwargs: Any) -> tuple[list[str], Any]:
    """One Anthropic streaming call, retried on transient failures."""

    async def _once() -> tuple[list[str], Any]:
        async with client.messages.stream(**kwargs) as stream:
            return await _read_stream(stream)

    return await call_llm_with_retry(_once)


async def _complete_turn(
    store: Any,
    *,
    customer_id: int,
    question: str,
    answer: str,
    turn: int,
    tool_calls: list[dict[str, Any]],
    steps: list[AgentStep],
    tool_names: list[str],
    started: float,
) -> AsyncIterator[AgentEvent]:
    """Guardrail-check, persist, and emit the terminal events for a finished answer."""
    redacted_by = check_answer(answer, SYSTEM_PROMPT)
    if redacted_by is not None:
        logger.warning(
            "Output guardrail %s redacted an answer for customer %s",
            redacted_by,
            customer_id,
        )
        safe_answer = REDACTED
    else:
        safe_answer = answer
        await store.append_exchange(customer_id, question, answer)

    # Final answers are emitted only after the guardrail check so WebSocket
    # clients never briefly see text that will be redacted.
    if safe_answer:
        yield AnswerDelta(turn=turn, text=safe_answer)

    yield TurnCompleted(turn=turn, used_tools=False)

    yield AgentCompleted(
        answer=safe_answer,
        model=ANTHROPIC_MODEL,
        tool_calls=tool_calls,
        steps=steps,
        available_tools=tool_names,
        elapsed_ms=_elapsed_ms(started),
        history_length=await store.history_length(customer_id),
        blocked=redacted_by is not None,
    )


async def run_agent(
    access_token: str,
    customer_id: int,
    question: str,
    *,
    top_k: int | None = None,
    reset: bool = False,
) -> AsyncIterator[AgentEvent]:
    """Answer one question, yielding progress events as the work happens.

    Always ends with `AgentCompleted` unless it raises. Memory is only written
    on the success path, so a failed or guardrailed turn leaves history untouched.
    """
    store = get_conversation_store()
    tool_calls: list[dict[str, Any]] = []
    steps: list[AgentStep] = []
    started = time.perf_counter()

    refused_by = check_question(question)
    if refused_by is not None:
        logger.warning(
            "Input guardrail %s refused a question from customer %s", refused_by, customer_id
        )
        # A refused question has no side effects at all: no model call, no MCP
        # session, and nothing written to memory — so injected instructions never
        # reach the context window of a later turn. No customer lock needed.
        yield TurnStarted(turn=1)
        yield AnswerDelta(turn=1, text=REFUSAL)
        yield TurnCompleted(turn=1, used_tools=False)
        yield AgentCompleted(
            answer=REFUSAL,
            model=ANTHROPIC_MODEL,
            tool_calls=[],
            steps=[],
            available_tools=[],
            elapsed_ms=_elapsed_ms(started),
            history_length=await store.history_length(customer_id),
            blocked=True,
        )
        return

    client = get_anthropic_client()

    async with customer_memory_lock(customer_id):
        if reset:
            await store.clear(customer_id)

        prior = await store.get_messages(customer_id)
        messages: list[dict[str, Any]] = [
            {"role": m["role"], "content": m["content"]} for m in prior
        ]
        messages.append({"role": "user", "content": question})

        async with McpToolClient(access_token) as mcp_client:
            tools = await mcp_client.list_anthropic_tools()
            tool_names = [tool["name"] for tool in tools]
            yield ToolsResolved(tools=tool_names)

            for turn in range(1, MAX_AGENT_TURNS + 1):
                yield TurnStarted(turn=turn)

                streamed_parts, response = await _stream_llm(
                    client,
                    model=ANTHROPIC_MODEL,
                    max_tokens=MAX_TOKENS,
                    system=SYSTEM_PROMPT,
                    tools=tools,
                    messages=messages,
                )

                if response.stop_reason != "tool_use":
                    text_blocks = [
                        block.text for block in response.content if block.type == "text"
                    ]
                    answer = "\n".join(text_blocks).strip()
                    async for event in _complete_turn(
                        store,
                        customer_id=customer_id,
                        question=question,
                        answer=answer,
                        turn=turn,
                        tool_calls=tool_calls,
                        steps=steps,
                        tool_names=tool_names,
                        started=started,
                    ):
                        yield event
                    return

                for chunk in streamed_parts:
                    yield AnswerDelta(turn=turn, text=chunk)

                # Text in a tool-use turn was thinking-out-loud, not the answer. Record
                # it before signalling the turn end so clients can move it in one go.
                for block in response.content:
                    if block.type == "text" and block.text.strip():
                        reasoning = ReasoningStep(turn=turn, text=block.text.strip())
                        steps.append(reasoning)
                        yield reasoning

                yield TurnCompleted(turn=turn, used_tools=True)

                tool_results: list[dict[str, Any]] = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue

                    tool_input = dict(block.input)
                    if top_k is not None and block.name == "search_policies":
                        tool_input.setdefault("top_k", top_k)

                    yield ToolCallStarted(turn=turn, name=block.name, input=tool_input)

                    call_started = time.perf_counter()
                    output = await mcp_client.call_tool(block.name, tool_input)

                    completed_call = ToolCallStep(
                        turn=turn,
                        name=block.name,
                        input=tool_input,
                        output=output,
                        duration_ms=_elapsed_ms(call_started),
                    )
                    steps.append(completed_call)
                    yield completed_call

                    tool_calls.append(
                        {
                            "name": block.name,
                            "input": tool_input,
                            "output_preview": output[:TOOL_OUTPUT_PREVIEW_CHARS],
                        }
                    )
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": output,
                        }
                    )

                messages.append({"role": "assistant", "content": response.content})
                messages.append({"role": "user", "content": tool_results})

            # Tool budget exhausted. One more call without tools forces a text
            # answer from whatever was gathered, so the user gets a response and
            # the turn is persisted instead of a 500 with a discarded question.
            final_turn = MAX_AGENT_TURNS + 1
            logger.info(
                "Customer %s hit tool-use turn limit; forcing a final answer",
                customer_id,
            )
            yield TurnStarted(turn=final_turn)
            _, response = await _stream_llm(
                client,
                model=ANTHROPIC_MODEL,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                messages=messages,
            )

            text_blocks = [
                block.text for block in response.content if block.type == "text"
            ]
            answer = "\n".join(text_blocks).strip() or (
                "I looked into this as far as I could with the available tools, but I "
                "still do not have a complete answer. Please rephrase, or ask me to "
                "open a support ticket for a human agent."
            )
            async for event in _complete_turn(
                store,
                customer_id=customer_id,
                question=question,
                answer=answer,
                turn=final_turn,
                tool_calls=tool_calls,
                steps=steps,
                tool_names=tool_names,
                started=started,
            ):
                yield event


async def run_agent_to_completion(
    access_token: str,
    customer_id: int,
    question: str,
    *,
    top_k: int | None = None,
    reset: bool = False,
) -> AgentCompleted:
    """Drain `run_agent` and return only its terminal event, for non-streaming callers."""
    async for event in run_agent(
        access_token,
        customer_id,
        question,
        top_k=top_k,
        reset=reset,
    ):
        if isinstance(event, AgentCompleted):
            return event
    raise AgentError("Agent finished without producing an answer.")
