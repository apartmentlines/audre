"""Own model conversations independently of any provider framework."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, JsonValue, model_validator

from audre.domain.contracts import Contract, JsonObject, ModelSelection, Name, Nonempty
from audre.domain.errors import ErrorCategory


class ModelCapabilities(Contract):
    """Capabilities of the effective provider/model combination."""

    structured_output: bool
    tools: bool
    structured_tools: bool


class ToolDefinition(Contract):
    """Describe an AUDRE-owned tool and its input schema to the model."""

    name: Name
    description: Nonempty
    parameters: JsonObject


class ToolCall(Contract):
    """Model-requested action to dispatch through the current worker."""

    id: Nonempty
    name: Name
    arguments: JsonObject


class ToolResult(Contract):
    """Return one tool call's output or safe error to the model."""

    call_id: Nonempty
    name: Name
    value: JsonValue
    error: bool = False


class AssistantPart(Contract):
    """Preserve ordered text, reasoning signatures and tool calls for temporary continuation."""

    kind: Literal["text", "reasoning", "tool"]
    text: str = ""
    call: ToolCall | None = None
    source_id: str | None = None
    provider: str | None = None
    signature: str | None = None
    details: JsonObject = Field(default_factory=dict)

    @model_validator(mode="after")
    def content_variant(self) -> Self:
        """Keep tool and signed-reasoning content in their explicit variants."""
        if (self.kind == "tool") != (self.call is not None):
            raise ValueError("tool parts require exactly one tool call")
        if self.signature is not None and self.kind != "reasoning":
            raise ValueError("only reasoning parts carry a reasoning signature")
        return self


class AssistantTurn(Contract):
    """AUDRE-owned continuation data; never a durable framework conversation or credential store."""

    selection: ModelSelection
    parts: list[AssistantPart] = Field(min_length=1)
    response_model: str | None = None
    provider: str | None = None
    response_id: str | None = None
    canonical_system: str | None = None
    details: JsonObject = Field(default_factory=dict)


class ModelMessage(Contract):
    """Temporary model conversation turn; never persisted as execution state."""

    role: Literal["system", "user", "assistant", "tool"]
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_results: list[ToolResult] = Field(default_factory=list)
    continuation: AssistantTurn | None = None

    @model_validator(mode="after")
    def role_content(self) -> Self:
        """Reject calls/results assigned to an incompatible role."""
        if self.tool_calls and self.role != "assistant":
            raise ValueError("only assistant messages may request tools")
        if self.tool_results and self.role != "tool":
            raise ValueError("tool results require the tool role")
        if self.role == "tool" and not self.tool_results:
            raise ValueError("tool messages require results")
        if self.continuation is not None and (
            self.role != "assistant" or self.text or self.tool_calls or self.tool_results
        ):
            raise ValueError("continuation must be the sole content of an assistant message")
        return self


class ModelRequest(Contract):
    """A direct model request with no framework-owned types or secrets."""

    selection: ModelSelection
    messages: list[ModelMessage] = Field(min_length=1)
    output_schema: JsonObject | None = None
    tools: list[ToolDefinition] = Field(default_factory=list)
    settings: JsonObject = Field(default_factory=dict)

    @model_validator(mode="after")
    def effective_selection(self) -> Self:
        """Model requests must resolve both names before crossing the boundary."""
        if self.selection.provider is None or self.selection.model is None:
            raise ValueError("a model request requires provider and model")
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("tool names must be unique")
        return self


class ModelUsage(Contract):
    """Normalized usage when reported by a provider."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class ModelFailure(Contract):
    """Provider refusal/validation/access failures translated to AUDRE terms."""

    category: ErrorCategory
    message: Nonempty
    retry_after: float | None = Field(default=None, ge=0)


class ModelResult(Contract):
    """One model response, either output, requested tools, or a normalized error."""

    kind: Literal["output", "tools", "error"]
    output: JsonValue = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    error: ModelFailure | None = None
    usage: ModelUsage = Field(default_factory=ModelUsage)
    continuation: AssistantTurn | None = None

    @model_validator(mode="after")
    def result_variant(self) -> Self:
        """Prevent contradictory success, tool and failure responses."""
        if self.kind == "tools" and not self.tool_calls:
            raise ValueError("tools result requires at least one tool call")
        if self.kind != "tools" and self.tool_calls:
            raise ValueError("only tools results may contain tool calls")
        if (self.kind == "error") != (self.error is not None):
            raise ValueError("error results require exactly one error")
        if self.kind != "output" and self.output is not None:
            raise ValueError("only output results may contain output")
        ids = [call.id for call in self.tool_calls]
        if len(ids) != len(set(ids)):
            raise ValueError("tool call IDs must be unique")
        if self.continuation is not None:
            calls = [part.call for part in self.continuation.parts if part.call is not None]
            if self.kind == "error" or calls != self.tool_calls:
                raise ValueError("continuation must agree with the successful result's tool calls")
        return self
