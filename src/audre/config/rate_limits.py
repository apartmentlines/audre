"""Validate global cooldown policy and partial per-site overrides."""

from __future__ import annotations

from typing import Self

from pydantic import Field, model_validator

from audre.domain.contracts import Contract, Name


class RateLimitPolicy(Contract):
    """Separate site throttling waits from finite transport-error retries."""

    initial_cooldown_seconds: float = Field(default=900, gt=0, le=86400, allow_inf_nan=False)
    multiplier: float = Field(default=2, ge=1, le=10, allow_inf_nan=False)
    max_cooldown_seconds: float = Field(default=3600, gt=0, le=604800, allow_inf_nan=False)
    jitter_fraction: float = Field(default=0.1, ge=0, le=1, allow_inf_nan=False)
    server_margin_seconds: float = Field(default=30, ge=0, le=600, allow_inf_nan=False)
    recovery_successes: int = Field(default=5, ge=2, le=1000)
    recovery_window_seconds: float = Field(default=600, gt=0, le=86400, allow_inf_nan=False)

    @model_validator(mode="after")
    def ordered_cooldowns(self) -> Self:
        """Reject fallback caps that would shorten the initial cooldown."""
        if self.max_cooldown_seconds < self.initial_cooldown_seconds:
            raise ValueError("max_cooldown_seconds must be at least initial_cooldown_seconds")
        return self


class RateLimitOverride(Contract):
    """Inherit omitted site fields from the installation's global policy."""

    initial_cooldown_seconds: float | None = None
    multiplier: float | None = None
    max_cooldown_seconds: float | None = None
    jitter_fraction: float | None = None
    server_margin_seconds: float | None = None
    recovery_successes: int | None = None
    recovery_window_seconds: float | None = None


class RateLimitSettings(Contract):
    """Resolve installation cooldown defaults with partial site overrides."""

    defaults: RateLimitPolicy = Field(default_factory=RateLimitPolicy)
    sites: dict[Name, RateLimitOverride] = Field(default_factory=dict)

    def for_site(self, site: str) -> RateLimitPolicy:
        """Validate the complete policy after merging a partial site override."""
        values = self.defaults.model_dump()
        override = self.sites.get(site)
        if override is not None:
            values.update(override.model_dump(exclude_unset=True, exclude_none=True))
        return RateLimitPolicy.model_validate(values)

    @model_validator(mode="after")
    def valid_sites(self) -> Self:
        """Fail invalid site policy before opening a browser."""
        for name in self.sites:
            self.for_site(name)
        return self
