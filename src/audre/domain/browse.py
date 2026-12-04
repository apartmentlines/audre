"""Define chronological browsing requests, bounded context and typed error outcomes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import AwareDatetime, Field, field_validator, model_validator

from audre.domain.contracts import Contract, Name, StoredRecord
from audre.presentation.contracts import SchemaContext


class BrowseError(Exception):
    """Carry a safe actionable message and HTTP-independent error category."""

    def __init__(
        self,
        message: str,
        kind: Literal["invalid", "stale", "limit", "missing", "corrupt"] = "invalid",
        record_id: int | None = None,
    ) -> None:
        super().__init__(message)
        self.kind: Literal["invalid", "stale", "limit", "missing", "corrupt"] = kind
        self.record_id: int | None = record_id


class BrowseRequest(Contract):
    """Select matches with UTC half-open bounds and explicit thread/focus semantics."""

    entity: Name
    target: str | None = Field(default=None, min_length=1, max_length=4096)
    time_field: Literal["source_posted", "first_published", "content_changed"] = "source_posted"
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    order: Literal["asc", "desc"] = "desc"
    page_size: int = Field(default=50, ge=1, le=200)
    view: Literal["nested", "chronological", "thread"] = "nested"
    thread_id: int | None = Field(default=None, gt=0)
    focus: int | None = Field(default=None, gt=0)
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)

    @field_validator("since", "until")
    @classmethod
    def utc(cls, value: datetime | None) -> datetime | None:
        """Normalize aware boundaries without replacing unknown record dates."""
        return value.astimezone(UTC) if value is not None else None

    @model_validator(mode="after")
    def consistent_selection(self) -> Self:
        """Reject invalid windows and combinations that silently change thread meaning."""
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("since must precede until")
        if (self.view == "thread") != (self.thread_id is not None):
            raise ValueError("thread view requires a thread record ID")
        if self.focus is not None and (self.thread_id is None or self.cursor is not None):
            raise ValueError("focus requires a thread and cannot be combined with a cursor")
        if self.view == "thread" and (self.since is not None or self.until is not None):
            raise ValueError("thread membership is not limited by date filters")
        return self


class BrowseRecord(Contract):
    """Label match/context membership and iterative tree position explicitly."""

    record: StoredRecord
    is_match: bool
    depth: int = Field(default=0, ge=0)
    group_id: int
    boundary: str | None = None


class BrowsePage(Contract):
    """Return bounded current values and their immutable schema snapshots."""

    records: list[BrowseRecord]
    schemas: list[SchemaContext]
    total_matches: int = Field(ge=0)
    watermark: int = Field(ge=0)
    next_cursor: str | None = None
    notices: list[str] = Field(default_factory=list)


class EntityTab(Contract):
    """Discover stored and configured namespaces without writing catalog entries."""

    name: Name
    display_name: str
    configured: bool


class TargetPage(Contract):
    """Bound canonical target choices independently of record pagination."""

    targets: list[str]
    names: dict[str, str] = Field(default_factory=dict)
    next_after: str | None = None


class EntitySummary(Contract):
    """All-time entity/target evidence, kept distinct from filtered match counts."""

    entity: Name | None
    target: str | None
    watermark: int
    records: int
    posts: int | None = None
    comments: int | None = None
    unclassified: int | None = None
    source_start: AwareDatetime | None = None
    source_end: AwareDatetime | None = None
    unknown_source_dates: int = 0
    first_observed: AwareDatetime | None = None
    last_observed: AwareDatetime | None = None
    feed_only: bool = False
    latest_feed_boundary: AwareDatetime | None = None
    notices: list[str] = Field(default_factory=list)


class BrowseView(Contract):
    """Keep the page, header and selectors on a single short database snapshot."""

    page: BrowsePage
    summary: EntitySummary
    tabs: list[EntityTab]
    targets: TargetPage
    target_names: dict[str, str] = Field(default_factory=dict)


class RecordDetail(Contract):
    """Explicit full-record inspection, separate from bounded list previews."""

    record: StoredRecord
    schema_context: SchemaContext
    watermark: int
    target_name: str | None = None
