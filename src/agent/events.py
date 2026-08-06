"""Events emitted by the agent loop.

Two transports consume the same stream: `POST /ask` collects it into a single
response, while `/ws/chat` forwards each event as it is produced. `kind` is the
discriminator both the Pydantic unions and the browser client switch on.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


class ReasoningStep(BaseModel):
    """Text the model produced while still deciding which tools to call."""

    kind: Literal["reasoning"] = "reasoning"
    turn: int
    text: str


class ToolCallStep(BaseModel):
    """One finished MCP tool invocation with its arguments and untruncated result."""

    kind: Literal["tool_call"] = "tool_call"
    turn: int
    name: str
    input: dict[str, Any]
    output: str
    duration_ms: int


AgentStep = Annotated[ReasoningStep | ToolCallStep, Field(discriminator="kind")]


class ToolsResolved(BaseModel):
    """The tool schemas the MCP server advertised for this run."""

    kind: Literal["tools_resolved"] = "tools_resolved"
    tools: list[str]


class TurnStarted(BaseModel):
    kind: Literal["turn_started"] = "turn_started"
    turn: int


class AnswerDelta(BaseModel):
    """A chunk of model text for the final answer turn.

    Emitted only after output guardrails pass, so clients never see text that
    will be redacted. Tool-turn thinking-out-loud uses the same event kind but
    is reconciled on `TurnCompleted` when `used_tools` is True.
    """

    kind: Literal["answer_delta"] = "answer_delta"
    turn: int
    text: str


class TurnCompleted(BaseModel):
    """End of one model turn.

    `used_tools` tells a client whether the text it just streamed was the final
    answer (False) or reasoning it should move into the trace (True).
    """

    kind: Literal["turn_completed"] = "turn_completed"
    turn: int
    used_tools: bool


class ToolCallStarted(BaseModel):
    """A tool call is about to be dispatched; the result is not in yet."""

    kind: Literal["tool_started"] = "tool_started"
    turn: int
    name: str
    input: dict[str, Any]


class AgentCompleted(BaseModel):
    """Terminal event carrying the full result, including the replayable trace."""

    kind: Literal["completed"] = "completed"
    answer: str
    model: str
    tool_calls: list[dict[str, Any]]
    steps: list[AgentStep] = Field(default_factory=list)
    available_tools: list[str] = Field(default_factory=list)
    elapsed_ms: int = 0
    history_length: int = 0
    blocked: bool = Field(
        default=False,
        description="True when a guardrail supplied this answer instead of the model.",
    )


AgentEvent = (
    ToolsResolved
    | TurnStarted
    | AnswerDelta
    | ReasoningStep
    | ToolCallStarted
    | ToolCallStep
    | TurnCompleted
    | AgentCompleted
)
