"""Define paginated record and diagnostic observation contracts."""

from __future__ import annotations

from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from audre.domain.contracts import Contract, JsonObject, Name, StoredRecord
from audre.domain.target_queries import TargetIdentity
from audre.domain.target_views import TargetInfo


class ThreadQuery(Contract):
    """Select a whole discussion using any retained member within an explicit entity."""

    entity: Name
    record_id: int = Field(ge=1, description="Any stored member's record.id from records.")
    target: str | None = Field(
        default=None,
        min_length=1,
        max_length=4096,
        description="Optional canonical target or stored alias to constrain the discussion.",
    )


class RecordQuery(Contract):
    """Select immutable match membership with complete current committed values."""

    record_ids: list[int] = Field(default_factory=list)
    thread: ThreadQuery | None = Field(
        default=None,
        description="Read all retained thread members, paging as necessary. Cannot combine with other identity, provenance, date or incremental selectors. Missing parents remain explicit source-identity evidence.",
    )
    order: Literal["id", "asc", "desc"] = Field(
        default="id",
        description="Match pagination order: id for incremental sweeps, or asc/desc by time_field with ID ties and unknown dates last. With new_in_context, output remains parent-first while matching pages follow this order.",
    )
    entities: list[Name] = Field(default_factory=list)
    targets: list[TargetIdentity] = Field(
        default_factory=list,
        max_length=200,
        description="Exact entity/target selections discovered through targets. OR within this list, AND with other filters; empty means no target restriction.",
    )
    profile: Name | None = None
    plan: Name | None = None
    run_id: UUID | None = None
    time_field: Literal["source_posted", "first_published", "content_changed"] = Field(
        default="first_published",
        description="Timestamp for date filters: source posting, first AUDRE publication, or last stored content change. For incremental reads, first_published selects newly collected records; content_changed includes updates.",
    )
    since: AwareDatetime | None = Field(
        default=None,
        description="Inclusive lower bound on time_field; requires a timezone. Unknown timestamps are excluded when date bounds are supplied.",
    )
    until: AwareDatetime | None = Field(
        default=None,
        description="Exclusive upper bound on time_field; requires a timezone and must follow since.",
    )
    after_publication: int = Field(
        default=0,
        ge=0,
        description="For incremental reading, supply the previous completed sweep's next_after_publication; zero starts from all retained publications.",
    )
    mode: Literal["new_only", "new_in_context"] = Field(
        default="new_only",
        description="new_only returns matches; new_in_context also returns available ancestors, which may repeat across pages and are marked is_match=false.",
    )
    page_size: int = Field(
        default=50,
        ge=1,
        le=500,
        description="Maximum matching records per page; ancestor context may increase the returned record count.",
    )
    max_response_records: int = Field(
        default=2000,
        ge=1,
        le=20000,
        description="Total records including ancestors. Incomplete context is never silently truncated; reduce page_size or increase this bound on a limit error.",
    )
    max_response_bytes: int = Field(
        default=4_000_000,
        ge=1024,
        le=32_000_000,
        description="Complete JSON response byte limit including schemas and target metadata; oversized responses fail explicitly.",
    )
    cursor: str | None = Field(
        default=None,
        description="Previous next_cursor with unchanged selection, including after_publication. Omit to begin a sweep; restart if permissions invalidate the cursor.",
    )

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        """Reject reversed windows and invalid record identities."""
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("since must precede until")
        if any(value < 1 for value in self.record_ids):
            raise ValueError("record_ids must be positive")
        if self.thread is not None and any(
            (
                self.record_ids,
                self.entities,
                self.targets,
                self.profile,
                self.plan,
                self.run_id,
                self.since,
                self.until,
                self.after_publication,
            )
        ):
            raise ValueError(
                "thread cannot be combined with identity, provenance, date or incremental selectors"
            )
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
    is_match: bool = Field(
        description="False marks an ancestor included only for context; it does not advance incremental match progress."
    )
    matched_observation: MatchObservation | None = None


class RecordPage(Contract):
    """Bounded page with complete context and once-per-schema metadata."""

    records: list[QueryRecord]
    thread_root_unavailable: bool | None = Field(
        default=None,
        description="For thread reads, true means the root is not collected; available fragments are returned without inventing parent links. Null for ordinary record queries.",
    )
    schemas: list[JsonObject]
    target_metadata: list[TargetInfo] = Field(
        description="Current metadata once per entity/target in returned records, including ancestors; not historical metadata at the record's publication."
    )
    total_matches: int = Field(
        description="Matching records across the sweep, excluding ancestor-only context."
    )
    snapshot_publication: int = Field(
        description="Publication horizon fixing match membership for all pages in this sweep."
    )
    next_cursor: str | None = Field(
        description="Pass as cursor with unchanged selection to read the next page; null means this sweep is complete."
    )
    next_after_publication: int | None = Field(
        description="For ordinary record queries, save when the sweep completes and use as after_publication in the next incremental query. Null while more pages remain or for full-thread selection."
    )
    consistency: Literal["fixed_membership_current_values"] = Field(
        default="fixed_membership_current_values",
        description="Match membership is fixed at the publication horizon; record payloads and target metadata are current stored values on each page.",
    )
