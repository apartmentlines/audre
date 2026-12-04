"""Translate direct model messages without dropping signed tool-conversation content."""

from __future__ import annotations

import json

from jsonschema import Draft202012Validator
from pydantic import TypeAdapter
from pydantic_core import to_jsonable_python
from pydantic_ai import messages as wire
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.output import OutputObjectDefinition
from pydantic_ai.tools import ToolDefinition as WireTool

from audre.domain.contracts import JsonObject
from audre.domain.errors import ConfigurationError
from audre.domain.models import (
    AssistantPart,
    AssistantTurn,
    ModelRequest,
    ModelResult,
    ModelUsage,
    ToolCall,
)


class Translation:
    """Keep framework history transient and return only validated AUDRE contracts."""

    objects: TypeAdapter[JsonObject] = TypeAdapter(JsonObject)

    @classmethod
    def details(cls, value: object) -> JsonObject:
        """Normalize provider metadata such as timestamps into the owned JSON contract."""
        return cls.objects.validate_python(to_jsonable_python(value or {}))

    @classmethod
    def messages(cls, request: ModelRequest) -> list[wire.ModelMessage]:
        """Translate ordered messages and return signed content only to its selected model."""
        result: list[wire.ModelMessage] = []
        for message in request.messages:
            if message.continuation is not None:
                turn = message.continuation
                if turn.selection != request.selection:
                    raise ConfigurationError(
                        "Model continuation belongs to a different provider/model"
                    )
                result.append(
                    wire.ModelResponse(
                        parts=[cls.restore(part) for part in turn.parts],
                        model_name=turn.response_model,
                        provider_name=turn.provider,
                        provider_response_id=turn.response_id,
                        canonical_system=turn.canonical_system,
                        provider_details=turn.details or None,
                    )
                )
            elif message.role == "assistant":
                parts: list[wire.ModelResponsePart] = []
                if message.text:
                    parts.append(wire.TextPart(message.text))
                parts.extend(
                    wire.ToolCallPart(call.name, call.arguments, call.id)
                    for call in message.tool_calls
                )
                result.append(wire.ModelResponse(parts=parts))
            elif message.role == "tool":
                result.append(
                    wire.ModelRequest(
                        parts=[
                            wire.ToolReturnPart(
                                tool_name=item.name,
                                content=item.value,
                                tool_call_id=item.call_id,
                                outcome="failed" if item.error else "success",
                            )
                            for item in message.tool_results
                        ]
                    )
                )
            else:
                part = (
                    wire.SystemPromptPart(message.text)
                    if message.role == "system"
                    else wire.UserPromptPart(message.text)
                )
                result.append(wire.ModelRequest(parts=[part]))
        return result

    @staticmethod
    def restore(part: AssistantPart) -> wire.ModelResponsePart:
        """Restore supported response parts with provider-required IDs and signatures intact."""
        if part.kind == "tool" and part.call is not None:
            return wire.ToolCallPart(
                part.call.name,
                part.call.arguments,
                part.call.id,
                id=part.source_id,
                provider_name=part.provider,
                provider_details=part.details or None,
            )
        if part.kind == "reasoning":
            return wire.ThinkingPart(
                part.text,
                id=part.source_id,
                signature=part.signature,
                provider_name=part.provider,
                provider_details=part.details or None,
            )
        return wire.TextPart(
            part.text,
            id=part.source_id,
            provider_name=part.provider,
            provider_details=part.details or None,
        )

    @staticmethod
    def parameters(request: ModelRequest) -> ModelRequestParameters:
        """Request native JSON schema and explicit function tools without an agent runtime."""
        return ModelRequestParameters(
            function_tools=[
                WireTool(
                    name=tool.name,
                    description=tool.description,
                    parameters_json_schema=tool.parameters,
                )
                for tool in request.tools
            ],
            output_mode="native" if request.output_schema is not None else "text",
            output_object=(
                OutputObjectDefinition(json_schema=request.output_schema, name="audre_output")
                if request.output_schema is not None
                else None
            ),
        )

    @classmethod
    def part(cls, part: wire.ModelResponsePart) -> AssistantPart:
        """Reject unsupported modalities instead of silently dropping response information."""
        if isinstance(part, wire.TextPart):
            if part.citations:
                raise ValueError("Model citations are not supported by the text contract")
            return AssistantPart(
                kind="text",
                text=part.content,
                source_id=part.id,
                provider=part.provider_name,
                details=cls.details(part.provider_details),
            )
        if isinstance(part, wire.ThinkingPart):
            return AssistantPart(
                kind="reasoning",
                text=part.content,
                source_id=part.id,
                provider=part.provider_name,
                signature=part.signature,
                details=cls.details(part.provider_details),
            )
        if isinstance(part, wire.ToolCallPart):
            arguments = json.loads(part.args) if isinstance(part.args, str) else part.args
            return AssistantPart(
                kind="tool",
                call=ToolCall(
                    id=part.tool_call_id,
                    name=part.tool_name,
                    arguments=cls.objects.validate_python(arguments),
                ),
                source_id=part.id,
                provider=part.provider_name,
                details=cls.details(part.provider_details),
            )
        raise ValueError("Model returned an unsupported response part")

    @classmethod
    def result(cls, request: ModelRequest, response: wire.ModelResponse) -> ModelResult:
        """Validate output and requested tool arguments before returning any model action."""
        if response.finish_reason in {"length", "content_filter", "error"}:
            raise ValueError("Model response did not complete successfully")
        parts = [cls.part(part) for part in response.parts]
        turn = AssistantTurn(
            selection=request.selection,
            parts=parts,
            response_model=response.model_name,
            provider=response.provider_name,
            response_id=response.provider_response_id,
            canonical_system=response.canonical_system,
            details=cls.details(response.provider_details),
        )
        usage = ModelUsage(
            input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens
        )
        calls = [part.call for part in parts if part.call is not None]
        if calls:
            tools = {tool.name: tool for tool in request.tools}
            for call in calls:
                if call.name not in tools:
                    raise ValueError("Model requested an unavailable tool")
                Draft202012Validator(tools[call.name].parameters).validate(call.arguments)
            return ModelResult(kind="tools", tool_calls=calls, usage=usage, continuation=turn)
        text = "".join(part.text for part in parts if part.kind == "text")
        if not text:
            raise ValueError("Model returned no supported output")
        output = json.loads(text) if request.output_schema is not None else text
        if request.output_schema is not None:
            Draft202012Validator(request.output_schema).validate(output)
        return ModelResult(kind="output", output=output, usage=usage, continuation=turn)
