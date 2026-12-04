"""Expose synchronous direct model execution with normalized errors and capability checks."""

from __future__ import annotations

from typing import ClassVar

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import cast
from urllib.parse import urlsplit

import httpx2
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_ai.direct import model_request
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelHTTPError,
    ModelConnectionError,
    ModelQuotaExceededError,
    UserError,
)
from pydantic_ai.profiles import ModelProfile
from pydantic_ai.settings import ModelSettings

from audre.config.credentials import Credentials, PROVIDER_CREDENTIALS
from audre.config.settings import ProviderSettings
from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.models import (
    ModelCapabilities,
    ModelFailure,
    ModelRequest,
    ModelResult,
    ModelUsage,
)
from audre.domain.retry import RetryTiming
from audre.models.pydantic_backend.factory import ModelFactory
from audre.models.pydantic_backend.translation import Translation


class CallSettings(BaseModel):
    """Validate bounded shared controls before sending provider-specific options."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    max_tokens: int = Field(default=4096, gt=0)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    seed: int | None = None
    stop_sequences: list[str] | None = None
    parallel_tool_calls: bool | None = None
    timeout: float = Field(default=60, gt=0, le=3600)


class PydanticProvider:
    """Perform one request; the plan runner owns retries and tool dispatch."""

    provider_settings: dict[str, set[str]] = {
        "openai": {"openai_reasoning_effort"},
        "anthropic": {"anthropic_thinking"},
        "google": {"google_thinking_config"},
        "openrouter": {"openrouter_reasoning"},
    }

    def __init__(
        self,
        name: str,
        credentials: Credentials,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        configuration: ProviderSettings | None = None,
    ) -> None:
        if name not in PROVIDER_CREDENTIALS:
            raise ConfigurationError("Unsupported model provider")
        self.name: str = name
        self.credentials: Credentials = credentials
        self.transport: httpx2.AsyncBaseTransport | None = transport
        self.configuration: ProviderSettings = configuration or ProviderSettings()

    def settings(self, values: JsonObject) -> ModelSettings:
        """Accept shared controls and only this provider's explicitly supported options."""
        scoped = {
            key: value for key, value in values.items() if key in self.provider_settings[self.name]
        }
        common = {key: value for key, value in values.items() if key not in scoped}
        common.setdefault("timeout", self.configuration.timeout_seconds)
        try:
            validated = CallSettings.model_validate(common)
        except ValidationError as exc:
            raise ConfigurationError("Invalid or unsupported model settings") from exc
        settings = validated.model_dump(exclude_none=True, exclude_unset=True) | scoped
        settings["request_timeout"] = validated.timeout
        settings["timeout"] = validated.timeout
        settings["max_tokens"] = validated.max_tokens
        return cast(ModelSettings, cast(object, settings))

    async def router_profile(self, model: str, client: httpx2.AsyncClient) -> ModelProfile:
        """Check the selected OpenRouter model's advertised tools and structured output support."""
        base_url = self.configuration.base_url or "https://openrouter.ai/api/v1"
        response = await client.get(f"{base_url.rstrip('/')}/models")
        response.raise_for_status()
        if len(response.content) > 16_777_216:
            raise ConfigurationError("OpenRouter model catalog exceeds the parsing budget")
        packet = response.json()
        if not isinstance(packet, dict) or not isinstance(packet.get("data"), list):
            raise ConfigurationError("OpenRouter model catalog was not recognized")
        entry = next(
            (
                entry
                for entry in packet["data"]
                if isinstance(entry, dict) and entry.get("id") == model
            ),
            None,
        )
        if entry is None:
            raise ConfigurationError("Selected model is not in the OpenRouter catalog")
        parameters = entry.get("supported_parameters")
        if not isinstance(parameters, list):
            raise ConfigurationError("OpenRouter model capabilities are unavailable")
        return {
            "supports_tools": "tools" in parameters,
            "supports_json_schema_output": "structured_outputs" in parameters,
        }

    async def execute(
        self, model_name: str, request: ModelRequest | None
    ) -> ModelResult | ModelCapabilities:
        """Own and close transport inside the call's event loop, with no shared SDK state."""
        ModelFactory.validate_name(self.name, model_name)
        self.validate_endpoint()
        key = self.credentials.require(PROVIDER_CREDENTIALS[self.name])
        settings = self.settings(request.settings if request else {})
        async with httpx2.AsyncClient(
            transport=self.transport, timeout=self.configuration.timeout_seconds
        ) as client:
            profile = (
                await self.router_profile(model_name, client) if self.name == "openrouter" else None
            )
            model = ModelFactory.create(
                self.name, model_name, key, client, profile, self.configuration.base_url
            )
            capabilities = ModelCapabilities(
                structured_output=bool(model.profile.get("supports_json_schema_output", False)),
                tools=bool(model.profile.get("supports_tools", False)),
                structured_tools=bool(
                    model.profile.get("supports_json_schema_output", False)
                    and model.profile.get("supports_tools", False)
                    and (
                        self.name != "google"
                        or model.profile.get("google_supports_tool_combination", False)
                    )
                ),
            )
            if request is None:
                return capabilities
            if request.output_schema is not None and not capabilities.structured_output:
                raise ConfigurationError("Selected model does not support native structured output")
            if request.tools and not capabilities.tools:
                raise ConfigurationError("Selected model does not support tools")
            if (
                request.output_schema is not None
                and request.tools
                and not capabilities.structured_tools
            ):
                raise ConfigurationError(
                    "Selected model cannot combine structured output and tools"
                )
            if request.output_schema is not None:
                Draft202012Validator.check_schema(request.output_schema)
                if request.output_schema.get("type") != "object":
                    raise ConfigurationError("Structured model output requires an object schema")
            for tool in request.tools:
                Draft202012Validator.check_schema(tool.parameters)
                if tool.parameters.get("type") != "object":
                    raise ConfigurationError("Tool parameters require an object schema")
            response = await model_request(
                model,
                Translation.messages(request),
                model_settings=settings,
                model_request_parameters=Translation.parameters(request),
                instrument=False,
            )
            try:
                return Translation.result(request, response)
            except Exception as exc:
                return ModelResult(
                    kind="error",
                    error=self.failure(exc),
                    usage=ModelUsage(
                        input_tokens=response.usage.input_tokens,
                        output_tokens=response.usage.output_tokens,
                    ),
                )

    def validate_endpoint(self) -> None:
        """Validate configured transport locations only for the selected provider."""
        if self.configuration.base_url is None:
            return
        location = urlsplit(self.configuration.base_url)
        if (
            location.scheme not in {"https", "http"}
            or not location.hostname
            or location.username
            or location.password
            or location.query
            or location.fragment
        ):
            raise ConfigurationError(
                "Provider base URL must be an HTTP(S) endpoint without credentials or query"
            )

    @staticmethod
    def failure(exc: Exception) -> ModelFailure:
        """Publish safe categories only; provider response bodies and credentials stay private."""
        if isinstance(exc, AudreError):
            return ModelFailure(
                category=exc.category, message=str(exc), retry_after=exc.retry_after
            )
        if isinstance(exc, UserError):
            return ModelFailure(
                category=ErrorCategory.CONFIGURATION,
                message="Selected model does not support the requested configuration",
            )
        if isinstance(exc, ModelQuotaExceededError):
            return ModelFailure(
                category=ErrorCategory.HARD, message="Model provider quota is exhausted"
            )
        if isinstance(exc, ModelHTTPError):
            transient = exc.status_code in {408, 429} or exc.status_code >= 500
            return ModelFailure(
                category=ErrorCategory.TRANSIENT if transient else ErrorCategory.HARD,
                message=f"Model provider returned HTTP {exc.status_code}",
                retry_after=exc.retry_after,
            )
        if isinstance(exc, (ModelConnectionError, httpx2.TransportError, TimeoutError)):
            return ModelFailure(
                category=ErrorCategory.TRANSIENT, message="Model connection failed or timed out"
            )
        if isinstance(exc, httpx2.HTTPStatusError):
            transient = exc.response.status_code in {408, 429} or exc.response.status_code >= 500
            return ModelFailure(
                category=ErrorCategory.TRANSIENT if transient else ErrorCategory.HARD,
                message=f"Model catalog returned HTTP {exc.response.status_code}",
                retry_after=RetryTiming.parse(exc.response.headers.get("retry-after")),
            )
        if isinstance(exc, ModelAPIError):
            return ModelFailure(
                category=ErrorCategory.HARD, message="Model provider rejected the request"
            )
        return ModelFailure(
            category=ErrorCategory.HARD, message="Model response or request failed validation"
        )

    def capabilities(self, model: str) -> ModelCapabilities:
        """Validate only the selected provider and never require unused credentials."""
        try:
            result = self.run(model, None)
        except Exception as exc:
            failure = self.failure(exc)
            raise AudreError(failure.message, failure.category, failure.retry_after) from None
        assert isinstance(result, ModelCapabilities)
        return result

    def run(self, model: str, request: ModelRequest | None) -> ModelResult | ModelCapabilities:
        """Keep the synchronous boundary compatible with an active Playwright driver loop."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return self.run_transport(model, request)
        copied = request.model_copy(deep=True) if request is not None else None
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="audre-model") as transport:
            return transport.submit(self.run_transport, model, copied).result()

    def run_transport(
        self, model: str, request: ModelRequest | None
    ) -> ModelResult | ModelCapabilities:
        """Create and close SDK/HTTP state on one loop; transfer only owned value contracts."""
        return asyncio.run(self.execute(model, request))

    def request(self, request: ModelRequest) -> ModelResult:
        """Synchronously execute one direct request and normalize all supported failures."""
        if request.selection.provider != self.name or request.selection.model is None:
            return ModelResult(
                kind="error",
                error=ModelFailure(
                    category=ErrorCategory.CONFIGURATION,
                    message="Model request does not match its selected provider",
                ),
            )
        try:
            result = self.run(request.selection.model, request)
        except Exception as exc:
            return ModelResult(kind="error", error=self.failure(exc))
        assert isinstance(result, ModelResult)
        return result
