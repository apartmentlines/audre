"""Define bounded relevance search shared by web and MCP readers."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from audre.domain.contracts import Contract, Name
from audre.domain.queries import RecordPage
from audre.domain.target_queries import TargetIdentity


class SearchQuery(Contract):
    """Combine filters with AND and array selections with OR, ordered by relevance."""

    text: str = Field(default="", max_length=2000)
    entities: list[Name] = Field(default_factory=list, max_length=200)
    targets: list[TargetIdentity] = Field(default_factory=list, max_length=200)
    kinds: list[Literal["post", "comment", "reply", "record"]] = Field(default_factory=list)
    time_field: Literal["source_posted", "first_published", "content_changed"] = Field(
        default="first_published",
        description="Timestamp for date filters: source posting, first AUDRE publication, or last stored content change.",
    )
    since: AwareDatetime | None = Field(
        default=None,
        description="Inclusive lower bound on time_field; requires a timezone. Unknown timestamps are excluded when date bounds are supplied.",
    )
    until: AwareDatetime | None = Field(
        default=None,
        description="Exclusive upper bound on time_field; requires a timezone and must follow since.",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Previous next_offset with unchanged query and filters; zero starts a new search. Pages reflect the current index rather than a fixed snapshot.",
    )
    page_size: int = Field(default=20, ge=1, le=100)
    mode: Literal["new_only", "new_in_context"] = Field(
        default="new_only",
        description="new_in_context includes full available ancestor chains marked is_match=false.",
    )
    max_response_records: int = Field(default=2000, ge=1, le=20000)
    max_response_bytes: int = Field(default=4_000_000, ge=1024, le=32_000_000)

    @model_validator(mode="after")
    def bounds(self) -> Self:
        """Keep date windows half-open with increasing bounds."""
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("since must precede until")
        return self


class SearchHit(Contract):
    """A relevance-ranked match with a safe plain-text excerpt and stable reference."""

    record_id: int
    entity: str
    target: str
    kind: str
    title: str
    excerpt: str


class SearchResult(Contract):
    """Keep unavailable search distinct from an empty match set and uncertain coverage."""

    availability: Literal["available", "disabled", "unavailable", "not_indexed"]
    hits: list[SearchHit] = Field(default_factory=list)
    records: RecordPage | None = None
    estimated_total: int | None = None
    next_offset: int | None = Field(
        default=None,
        description="Pass as offset with unchanged query and filters; null ends pagination. Totals are estimates and index changes can shift later pages.",
    )
    notices: list[str] = Field(default_factory=list)
    consistency: Literal["live_relevance"] = "live_relevance"
