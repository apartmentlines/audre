"""Define paginated record and diagnostic observation contracts."""

from __future__ import annotations

from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from audre.domain.contracts import Contract, JsonObject, Name, StoredRecord


class RecordQuery(Contract):
    """Select immutable match membership with complete current committed values."""

    record_ids: list[int] = Field(default_factory=list)
    entities: list[Name] = Field(default_factory=list)
    profile: Name | None = None
    plan: Name | None = None
    run_id: UUID | None = None
    time_field: Literal["source_posted", "first_published", "content_changed"] = "first_published"
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    after_publication: int = Field(default=0, ge=0)
    mode: Literal["new_only", "new_in_context"] = "new_only"
    page_size: int = Field(default=50, ge=1, le=500)
    max_response_records: int = Field(default=2000, ge=1, le=20000)
    max_response_bytes: int = Field(default=4_000_000, ge=1024, le=32_000_000)
    cursor: str | None = None

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        """Reject reversed windows and invalid record identities."""
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("since must precede until")
        if any(value < 1 for value in self.record_ids):
            raise ValueError("record_ids must be positive")
        return self


class MatchObservation(Contract):
    """Timestamp metadata used for stable membership at a publication boundary."""

    publication_id: int
    source_posted_at: AwareDatetime | None
    first_published_at: AwareDatetime
    content_changed_at: AwareDatetime


class QueryRecord(Contract):
    """Label each returned record as a match or ancestor-only context."""

    record: StoredRecord
    is_match: bool
    matched_observation: MatchObservation | None = None


class RecordPage(Contract):
    """Bounded page with complete context and once-per-schema metadata."""

    records: list[QueryRecord]
    schemas: list[JsonObject]
    total_matches: int
    snapshot_publication: int
    next_cursor: str | None
    next_after_publication: int | None
    consistency: Literal["fixed_membership_current_values"] = "fixed_membership_current_values"


class DiagnosticQuery(Contract):
    """Incremental diagnostic filters shared by local and authorized remote services."""

    entities: list[Name] = Field(default_factory=list)
    run_id: UUID | None = None
    profile: Name | None = None
    plan: Name | None = None
    site: Name | None = None
    severity: Literal["debug", "info", "warning", "error"] | None = None
    category: str | None = None
    outcome: str | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    after_event_id: int = Field(default=0, ge=0)
    page_size: int = Field(default=50, ge=1, le=500)
    cursor: str | None = None

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        """Keep time windows half-open and ordered."""
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("since must precede until")
        return self


class EventPage(Contract):
    """A stable event-ID page, including any gaps left by diagnostic retention."""

    events: list[JsonObject]
    next_cursor: str | None
    next_after_event_id: int
    snapshot_event_id: int
