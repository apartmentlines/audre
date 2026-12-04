"""Register shared providers without exposing framework types to callers or plan steps."""

from __future__ import annotations

from audre.config.credentials import Credentials, PROVIDER_CREDENTIALS
from audre.config.settings import ModelsSettings
from audre.domain.contracts import ModelSelection
from audre.domain.errors import ConfigurationError
from audre.domain.interfaces import Provider
from audre.domain.models import ModelCapabilities, ModelRequest, ModelResult
from audre.domain.registry import Registry


class ModelService:
    """Resolve explicit selections and delegate through AUDRE's provider contract."""

    def __init__(
        self,
        credentials: Credentials,
        providers: Registry[Provider] | None = None,
        *,
        settings: ModelsSettings | None = None,
    ) -> None:
        self.providers: Registry[Provider] = providers or Registry[Provider]("provider")
        self.settings: ModelsSettings = settings or ModelsSettings()
        if providers is None:
            from audre.models.pydantic_backend.provider import PydanticProvider

            for name in PROVIDER_CREDENTIALS:
                self.providers.register(
                    name,
                    PydanticProvider(name, credentials, configuration=getattr(self.settings, name)),
                )

    def selection(self, overrides: ModelSelection | None = None) -> ModelSelection:
        """Resolve each step override independently from the configured global defaults."""
        return (overrides or ModelSelection()).inherit(self.settings)

    def validate(
        self, selection: ModelSelection, *, structured: bool = False, tools: bool = False
    ) -> ModelCapabilities:
        """Check known model requirements; Python-only steps need not call this method."""
        if selection.provider is None or selection.model is None:
            raise ConfigurationError("Model execution requires both provider and model")
        capabilities = self.providers.resolve(selection.provider).capabilities(selection.model)
        if structured and not capabilities.structured_output:
            raise ConfigurationError("Selected model does not support structured output")
        if tools and not capabilities.tools:
            raise ConfigurationError("Selected model does not support tools")
        if structured and tools and not capabilities.structured_tools:
            raise ConfigurationError("Selected model cannot combine structured output and tools")
        return capabilities

    def request(self, request: ModelRequest) -> ModelResult:
        """Use the request's effective selection without implicit retries or provider fallback."""
        assert request.selection.provider is not None
        return self.providers.resolve(request.selection.provider).request(request)
