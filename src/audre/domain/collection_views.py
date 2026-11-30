"""Describe stored collection counts separately from source and metadata observations."""

from __future__ import annotations

from pydantic import AwareDatetime, Field

from audre.domain.contracts import Contract


class DataCounts(Contract):
    """Count retained objects in an entity or canonical target scope."""

    records: int
    revisions: int
    observations: int
    feed_checkpoints: int = Field(
        description="Retained target/feed boundaries, including verified empty feeds; not a count of collection runs."
    )
    target_aliases: int = Field(
        description="Stored requested identifiers resolving to canonical targets."
    )
    targets: int = Field(
        description="Descriptive metadata rows; targets without metadata are not counted here. Use targets to discover the full inventory."
    )
    target_metrics: int = Field(
        description="Retained membership observations, including null, zero and unchanged counts."
    )


class CollectionSummary(Contract):
    """Compact all-time collection evidence without enumerating every target or feed."""

    entity: str
    target: str | None
    counts: DataCounts
    first_published_at: AwareDatetime | None = Field(
        description="Earliest first-publication time among current records; null when no records exist."
    )
    last_retrieved_at: AwareDatetime | None = Field(
        description="Latest record retrieval time; independent of source posting and metadata observation."
    )
    last_collection_at: AwareDatetime | None = Field(
        description="Latest successful feed run boundary; null when no feed evidence exists, not a wall-clock completion time."
    )
    latest_publication: AwareDatetime | None = Field(
        default=None,
        description="Latest successful record or verified-empty feed publication. Use analytics for individual feed coverage.",
    )
