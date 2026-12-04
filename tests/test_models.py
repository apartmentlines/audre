"""Run one adapter contract against real provider translations with controlled HTTP responses."""

from __future__ import annotations

import json
import asyncio

import httpx2
import pytest

from audre.config.credentials import Credentials, PROVIDER_CREDENTIALS
from audre.config.settings import ModelsSettings, ProviderSettings
from audre.domain.contracts import JsonObject, ModelSelection
from audre.domain.errors import ConfigurationError, ErrorCategory
from audre.domain.models import ModelMessage, ModelRequest, ToolDefinition, ToolResult
from audre.models.pydantic_backend.provider import PydanticProvider
from audre.models.service import ModelService

MODELS = {
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-sonnet-5-5",
    "google": "gemini-3.5-flash-lite",
    "openrouter": "openai/gpt-4.1-mini",
}
OUTPUT: JsonObject = {
    "type": "object",
    "properties": {"answer": {"type": "integer"}},
    "required": ["answer"],
    "additionalProperties": False,
}


class ProviderFixture:
    """Speak each provider's wire format so the production SDK and adapter do the conversion."""

    def __init__(self, name: str) -> None:
        self.name: str = name
        self.requests: list[JsonObject] = []
        self.catalog_reads: int = 0
        self.mode: str = "output"
        self.status: int = 200
        self.parameters: list[str] = ["tools", "structured_outputs"]
        self.urls: list[str] = []
        self.timeouts: list[object] = []

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        """Return deterministic output, tools, invalid data or a classified provider error."""
        self.urls.append(str(request.url))
        self.timeouts.append(request.extensions.get("timeout"))
        if request.method == "GET":
            self.catalog_reads += 1
            if self.mode == "catalog_failure":
                return httpx2.Response(429, headers={"retry-after": "9"})
            return httpx2.Response(
                200,
                json={"data": [{"id": MODELS[self.name], "supported_parameters": self.parameters}]},
            )
        self.requests.append(json.loads(request.content))
        if self.status != 200:
            return httpx2.Response(
                self.status,
                headers={"retry-after": "7"},
                json={
                    "error": {
                        "message": "private credential fixture-key",
                        "type": "rate_limit_error",
                        "code": self.status,
                    }
                },
            )
        text = '{"answer":"invalid"}' if self.mode == "invalid" else '{"answer":42}'
        if self.name == "google":
            parts = (
                [
                    {
                        "functionCall": {"name": "read", "args": {"target": "fixture"}},
                        "thoughtSignature": "c2lnbmVk",
                    }
                ]
                if self.mode == "tools"
                else [{"text": text}]
            )
            packet = {
                "candidates": [
                    {"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}
                ],
                "modelVersion": MODELS[self.name],
                "usageMetadata": {
                    "promptTokenCount": 11,
                    "candidatesTokenCount": 5,
                    "totalTokenCount": 16,
                },
            }
        elif self.name == "anthropic":
            content = (
                [
                    {
                        "type": "thinking",
                        "thinking": "fixture reasoning",
                        "signature": "signed-fixture",
                    },
                    {
                        "type": "tool_use",
                        "id": "call-1",
                        "name": "read",
                        "input": {"target": "fixture"},
                    },
                ]
                if self.mode == "tools"
                else [{"type": "text", "text": text}]
            )
            packet = {
                "id": "message-1",
                "type": "message",
                "role": "assistant",
                "model": MODELS[self.name],
                "content": content,
                "stop_reason": "tool_use" if self.mode == "tools" else "end_turn",
                "usage": {"input_tokens": 11, "output_tokens": 5},
            }
        else:
            message: dict[str, object] = {"role": "assistant", "content": text}
            if self.mode == "tools":
                message["content"] = "Read the fixture"
                message["tool_calls"] = [
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {"name": "read", "arguments": '{"target":"fixture"}'},
                    }
                ]
            packet = {
                "id": "completion-1",
                "provider": "fixture",
                "object": "chat.completion",
                "created": 1,
                "model": MODELS[self.name],
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if self.mode == "tools" else "stop",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16},
            }
        return httpx2.Response(200, json=packet)

    def provider(self) -> PydanticProvider:
        """Supply only this provider's credential and an in-memory HTTP transport."""
        return PydanticProvider(
            self.name,
            Credentials({PROVIDER_CREDENTIALS[self.name]: "fixture-key"}),
            transport=httpx2.MockTransport(self.respond),
        )

    def request(self) -> ModelRequest:
        """Use exactly the same AUDRE request contract for each selected backend."""
        return ModelRequest(
            selection=ModelSelection(provider=self.name, model=MODELS[self.name]),
            messages=[
                ModelMessage(role="system", text="Use the supplied contract."),
                ModelMessage(role="user", text="Return the fixture answer."),
            ],
            output_schema=OUTPUT,
        )


@pytest.mark.parametrize("name", MODELS)
def test_provider_structured_output_usage_and_invalid_response(name: str) -> None:
    """All four real adapters enforce output schemas and translate usage identically."""
    fixture = ProviderFixture(name)
    provider = fixture.provider()
    request = fixture.request()
    result = provider.request(request)
    assert result.kind == "output", result.error
    assert result.output == {"answer": 42}
    assert result.usage.input_tokens == 11
    assert result.usage.output_tokens == 5
    assert len(fixture.requests) == 1
    assert "fixture-key" not in result.model_dump_json()
    fixture.mode = "invalid"
    result = provider.request(request)
    assert result.kind == "error"
    assert result.error is not None and result.error.category == ErrorCategory.HARD
    assert result.usage.input_tokens == 11
    assert len(fixture.requests) == 2


@pytest.mark.parametrize("name", MODELS)
def test_provider_tool_conversation_preserves_signatures_and_results(name: str) -> None:
    """Round-trip actual provider tool messages, signed content and explicit error results."""
    fixture = ProviderFixture(name)
    fixture.mode = "tools"
    provider = fixture.provider()
    request = fixture.request()
    request.tools = [
        ToolDefinition(
            name="read",
            description="Read one fixture",
            parameters={
                "type": "object",
                "properties": {"target": {"type": "string"}},
                "required": ["target"],
                "additionalProperties": False,
            },
        )
    ]
    first = provider.request(request)
    assert first.kind == "tools", first.error
    assert len(first.tool_calls) == 1
    call = first.tool_calls[0]
    assert call.name == "read" and call.arguments == {"target": "fixture"}
    assert first.continuation is not None
    request.messages.extend(
        [
            ModelMessage(role="assistant", continuation=first.continuation),
            ModelMessage(
                role="tool",
                tool_results=[
                    ToolResult(
                        call_id=call.id,
                        name=call.name,
                        value={"error": "fixture unavailable"},
                        error=True,
                    )
                ],
            ),
        ]
    )
    fixture.mode = "output"
    second = provider.request(request)
    assert second.kind == "output", second.error
    outgoing = json.dumps(fixture.requests[-1])
    assert "fixture unavailable" in outgoing
    if name == "anthropic":
        assert "signed-fixture" in outgoing and '"is_error": true' in outgoing
    if name == "google":
        assert "c2lnbmVk" in outgoing
    assert len(fixture.requests) == 2


@pytest.mark.parametrize("name", MODELS)
def test_provider_failure_has_one_attempt_and_safe_retry_timing(name: str) -> None:
    """A rate-limited SDK makes one attempt; no raw error body or key crosses the boundary."""
    fixture = ProviderFixture(name)
    fixture.status = 429
    result = fixture.provider().request(fixture.request())
    assert result.kind == "error" and result.error is not None
    assert result.error.category == ErrorCategory.TRANSIENT
    assert result.error.retry_after == 7
    assert len(fixture.requests) == 1
    assert "private credential" not in result.model_dump_json()
    assert "fixture-key" not in result.model_dump_json()


def test_selection_credentials_capabilities_and_provider_settings() -> None:
    """Unused providers need no keys, invalid choices fail, and OpenRouter capabilities are checked."""
    service = ModelService(Credentials({}))
    assert service.providers.names() == tuple(sorted(MODELS))
    with pytest.raises(ConfigurationError, match="both provider and model"):
        service.validate(ModelSelection())
    fixture = ProviderFixture("openrouter")
    fixture.parameters = []
    result = fixture.provider().request(fixture.request())
    assert result.error is not None and result.error.category == ErrorCategory.CONFIGURATION
    assert fixture.catalog_reads == 1 and fixture.requests == []
    fixture = ProviderFixture("openai")
    request = fixture.request()
    request.selection.model = "claude-sonnet-4-5"
    result = fixture.provider().request(request)
    assert result.error is not None and result.error.category == ErrorCategory.CONFIGURATION
    assert fixture.requests == []
    request = fixture.request()
    request.settings = {"google_thinking_config": {"thinking_budget": 1}}
    result = fixture.provider().request(request)
    assert result.error is not None and result.error.category == ErrorCategory.CONFIGURATION
    assert fixture.requests == []
    missing = PydanticProvider("openai", Credentials({})).request(fixture.request())
    assert missing.error is not None and missing.error.category == ErrorCategory.CONFIGURATION


@pytest.mark.parametrize("name", MODELS)
def test_unavailable_tools_and_hard_provider_failures(name: str) -> None:
    """Reject an undeclared tool and hard authentication failures without retry or dispatch."""
    fixture = ProviderFixture(name)
    fixture.mode = "tools"
    result = fixture.provider().request(fixture.request())
    assert result.error is not None and result.error.category == ErrorCategory.HARD
    assert result.tool_calls == []
    fixture.status = 401
    result = fixture.provider().request(fixture.request())
    assert result.error is not None and result.error.category == ErrorCategory.HARD
    assert len(fixture.requests) == 2


def test_capability_combinations_catalog_failures_and_sync_boundary() -> None:
    """Unsupported combinations fail before inference and catalog retry timing survives."""
    fixture = ProviderFixture("google")
    request = fixture.request()
    request.selection.model = "gemini-2.5-flash"
    request.tools = [
        ToolDefinition(name="read", description="Fixture", parameters={"type": "object"})
    ]
    result = fixture.provider().request(request)
    assert result.error is not None and result.error.category == ErrorCategory.CONFIGURATION
    assert fixture.requests == []
    fixture = ProviderFixture("openrouter")
    fixture.mode = "catalog_failure"
    result = fixture.provider().request(fixture.request())
    assert result.error is not None and result.error.category == ErrorCategory.TRANSIENT
    assert result.error.retry_after == 9
    assert fixture.catalog_reads == 1 and fixture.requests == []

    async def inside_loop() -> None:
        provider = ProviderFixture("openai")
        result = provider.provider().request(provider.request())
        assert result.kind == "output", result.error
        assert result.output == {"answer": 42}
        assert len(provider.requests) == 1

    asyncio.run(inside_loop())


def test_signed_continuation_cannot_move_to_another_model() -> None:
    """Preserve provider-bound signed conversation state without replaying it across models."""
    fixture = ProviderFixture("openai")
    result = fixture.provider().request(fixture.request())
    assert result.continuation is not None
    request = fixture.request()
    request.selection.model = "gpt-4.1"
    request.messages.append(ModelMessage(role="assistant", continuation=result.continuation))
    rejected = fixture.provider().request(request)
    assert rejected.error is not None and rejected.error.category == ErrorCategory.CONFIGURATION
    assert len(fixture.requests) == 1


@pytest.mark.parametrize("name", MODELS)
def test_provider_scoped_endpoint_and_timeout(name: str) -> None:
    """Configured transport settings reach each real SDK, including OpenRouter catalog reads."""
    fixture = ProviderFixture(name)
    provider = PydanticProvider(
        name,
        Credentials({PROVIDER_CREDENTIALS[name]: "fixture-key"}),
        configuration=ProviderSettings(base_url="https://fixture.test/v1", timeout_seconds=17),
        transport=httpx2.MockTransport(fixture.respond),
    )
    result = provider.request(fixture.request())
    assert result.kind == "output", result.error
    assert all(url.startswith("https://fixture.test/") for url in fixture.urls)
    assert all(isinstance(value, dict) and value.get("read") == 17 for value in fixture.timeouts)


def test_global_selection_overrides_and_unused_provider_configuration() -> None:
    """Resolve independent override fields while leaving unused provider credentials untouched."""
    settings = ModelsSettings(
        provider="openai",
        model="gpt-4.1-mini",
        anthropic=ProviderSettings(base_url="unused-invalid-url"),
    )
    service = ModelService(Credentials({"OPENAI_API_KEY": "fixture-key"}), settings=settings)
    assert service.selection() == ModelSelection(provider="openai", model="gpt-4.1-mini")
    assert service.selection(ModelSelection(model="gpt-4.1")) == ModelSelection(
        provider="openai", model="gpt-4.1"
    )
    assert service.selection(ModelSelection(provider="google")) == ModelSelection(
        provider="google", model="gpt-4.1-mini"
    )
    assert service.validate(service.selection(), structured=True, tools=True).structured_tools
