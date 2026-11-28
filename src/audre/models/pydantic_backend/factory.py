"""Construct only the selected provider's direct model and disable SDK retry multiplication."""

from __future__ import annotations

import re

import httpx2
from pydantic_ai.models import Model
from pydantic_ai.profiles import ModelProfile

from audre.domain.errors import ConfigurationError


class ModelFactory:
    """Keep provider credentials and SDK construction inside the replaceable backend."""

    @staticmethod
    def validate_name(provider: str, model: str) -> None:
        """Reject incompatible provider namespaces without silently substituting a model."""
        patterns = {
            "openai": r"(?:gpt-|chatgpt-|o[0-9]|ft:)[A-Za-z0-9_.:/-]+",
            "anthropic": r"claude-[A-Za-z0-9_.-]+",
            "google": r"gemini-[A-Za-z0-9_.-]+",
            "openrouter": r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.:/-]+",
        }
        if provider not in patterns or re.fullmatch(patterns[provider], model) is None:
            raise ConfigurationError("Model name is not valid for the selected provider")

    @staticmethod
    def create(
        provider: str,
        model: str,
        key: str,
        client: httpx2.AsyncClient,
        profile: ModelProfile | None = None,
        base_url: str | None = None,
    ) -> Model:
        """Use caller-owned HTTP transport and one SDK attempt per request."""
        ModelFactory.validate_name(provider, model)
        if provider == "google":
            from google.genai.types import HttpRetryOptions
            from pydantic_ai.models.google import GoogleModel
            from pydantic_ai.providers.google import GoogleProvider

            return GoogleModel(
                model,
                provider=GoogleProvider(
                    api_key=key,
                    http_client=client,
                    base_url=base_url,
                    retry_options=HttpRetryOptions(attempts=1),
                ),
                profile=profile,
            )
        if provider == "anthropic":
            from anthropic import AsyncAnthropic
            from pydantic_ai.models.anthropic import AnthropicModel
            from pydantic_ai.providers.anthropic import AnthropicProvider

            sdk = AsyncAnthropic(api_key=key, http_client=client, max_retries=0, base_url=base_url)
            return AnthropicModel(
                model, provider=AnthropicProvider(anthropic_client=sdk), profile=profile
            )
        from openai import AsyncOpenAI

        if provider == "openrouter":
            from pydantic_ai.models.openrouter import OpenRouterModel
            from pydantic_ai.providers.openrouter import OpenRouterProvider

            sdk = AsyncOpenAI(
                api_key=key,
                base_url=base_url or "https://openrouter.ai/api/v1",
                http_client=client,
                max_retries=0,
            )
            return OpenRouterModel(
                model, provider=OpenRouterProvider(openai_client=sdk), profile=profile
            )
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        sdk = AsyncOpenAI(api_key=key, http_client=client, max_retries=0, base_url=base_url)
        return OpenAIChatModel(model, provider=OpenAIProvider(openai_client=sdk), profile=profile)
