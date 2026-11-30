"""Define bounded target discovery and membership-history requests for clients."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from audre.domain.contracts import Contract, Name
from audre.domain.collection_views import CollectionSummary
from audre.domain.target_views import MembershipObservation, TargetInfo


class TargetIdentity(Contract):
    """Select a canonical target or stored alias within one entity."""

    entity: Name = Field(
        description="Entity namespace from entities or targets; required to disambiguate identical URLs across entities."
    )
    target: str = Field(
        min_length=1,
        max_length=4096,
        description="Canonical identifier returned by targets, or a stored alias; display names are not accepted.",
    )


class TargetQuery(Contract):
    """Search an entity's targets or select one exact target, with bounded results."""

    entity: Name = Field(description="Permitted entity name discovered through entities.")
    include_summary: bool = Field(
        default=False,
        description="Include all-time collection counts and freshness for each returned target.",
    )
    target: str | None = Field(
        default=None,
        min_length=1,
        max_length=4096,
        description="Exact canonical identifier or stored alias; omit for discovery. Cannot be combined with search or cursor.",
    )
    search: str = Field(
        default="",
        max_length=4096,
        description="Name or identifier substring; omit to list all stored targets in the entity. Percent and underscore are literal characters.",
    )
    page_size: int = Field(default=50, ge=1, le=200)
    max_response_bytes: int = Field(
        default=4_000_000,
        ge=1024,
        le=32_000_000,
        description="Complete JSON response byte limit. Oversized responses fail; reduce page_size or increase this bound.",
    )
    cursor: str | None = Field(
        default=None,
        description="Previous next_cursor with unchanged selection, including include_summary. Omit to start over; permission changes can invalidate continuations.",
    )

    @model_validator(mode="after")
    def distinct_selection(self) -> Self:
        """Keep exact lookup separate from discovery and its continuation."""
        if self.target is not None and (self.search or self.cursor is not None):
            raise ValueError("target cannot be combined with search or cursor")
        return self


class TargetResult(Contract):
    """Current metadata, including targets without records or descriptive values."""

    targets: list[TargetInfo]
    collection_summaries: list[CollectionSummary] | None = Field(
        default=None,
        description="Only present when include_summary=true; joined by entity/target. These collection times are distinct from metadata observation times. Use analytics for individual feed coverage.",
    )
    next_cursor: str | None = Field(
        description="Pass as cursor with unchanged selection; null ends the listing or exact lookup."
    )
    consistency: Literal["current_values"] = Field(
        default="current_values",
        description="Each page reflects current stored names, inventory and metadata; concurrent collection may change search results.",
    )


class TargetHistoryQuery(TargetIdentity):
    """Select membership observations by observation time, newest first."""

    since: AwareDatetime | None = Field(
        default=None,
        description="Inclusive lower bound on metadata observation time; requires a timezone.",
    )
    until: AwareDatetime | None = Field(
        default=None,
        description="Exclusive upper bound on metadata observation time; requires a timezone and must follow since.",
    )
    page_size: int = Field(default=100, ge=1, le=200)
    cursor: str | None = Field(
        default=None,
        description="Previous next_cursor with the same entity, target and time bounds. Omit for a new sweep that includes later publications.",
    )

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        """Require a nonempty inclusive-start, exclusive-end interval."""
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("since must precede until")
        return self


class TargetHistoryResult(TargetIdentity):
    """Membership observations bounded by the first page's publication horizon."""

    site: str | None
    observations: list[MembershipObservation] = Field(
        description="Newest observation first, then descending publication_id for ties; includes null, zero and unchanged counts."
    )
    snapshot_publication: int = Field(
        description="Fixed publication horizon for this sweep; later publications, including backfilled observations, are excluded."
    )
    next_cursor: str | None = Field(
        description="Pass as cursor with unchanged selection to read older observations; null ends this sweep."
    )
