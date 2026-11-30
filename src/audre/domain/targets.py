"""Describe verified community metadata independently of discussion record schemas."""

from __future__ import annotations

from pydantic import AwareDatetime, Field

from audre.domain.contracts import Contract, Nonempty


class TargetMetadata(Contract):
    """Require an explicit observation for every field, including verified unavailable values."""

    target: Nonempty
    observed_at: AwareDatetime
    name: Nonempty | None
    description: str | None
    source_created_at: AwareDatetime | None
    member_count: int | None = Field(ge=0, strict=True)
