"""Specify bounded event queries, opaque continuation state and viewer output."""

from __future__ import annotations

from typing import override

from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictInt, field_validator, model_validator

from audre.domain.contracts import Contract, JsonObject, Name, Outcome
from audre.domain.errors import ErrorCategory
from audre.domain.severity import SeverityName
from audre.domain.target_queries import TargetIdentity


class ExecutionFilter(Contract):
    """Select execution identities with AND across fields and OR within arrays."""

    run_id: UUID | None = None
    attempt_id: UUID | None = None
    entities: list[Name] = Field(default_factory=list)
    targets: list[TargetIdentity] = Field(
        default_factory=list,
        max_length=200,
        description="Entity/target pairs, OR within this list and AND with other filters. Only explicitly attributed stored evidence matches; messages are never searched for ownership.",
    )
    profiles: list[Name] = Field(default_factory=list)
    plans: list[Name] = Field(default_factory=list)
    sites: list[Name] = Field(default_factory=list)
    outcomes: list[Outcome] = Field(default_factory=list)
    since: AwareDatetime | None = Field(default=None, description="Inclusive aware time bound")
    until: AwareDatetime | None = Field(default=None, description="Exclusive aware time bound")
    page_size: int = Field(default=50, ge=1, le=500)

    @field_validator("entities", "profiles", "plans", "sites", "outcomes", mode="after")
    @classmethod
    def normalize_values[T: str](cls, values: list[T]) -> list[T]:
        """Canonicalize equivalent filter arrays for query fingerprints."""
        return sorted(set(values))

    @field_validator("since", "until", mode="after")
    @classmethod
    def normalize_time(cls, value: datetime | None) -> datetime | None:
        """Normalize equivalent timezone offsets before binding cursors."""
        return value.astimezone(UTC) if value is not None else None

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        """Reject empty or reversed time intervals."""
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("since must precede until")
        return self


class StatusQuery(ExecutionFilter):
    """Read current execution summaries; time bounds select run start times."""

    since: AwareDatetime | None = Field(
        default=None, description="Inclusive lower bound on run start time; requires a timezone."
    )
    until: AwareDatetime | None = Field(
        default=None,
        description="Exclusive upper bound on run start time; requires a timezone and must follow since.",
    )


class StatusPageQuery(StatusQuery):
    """Page current run summaries and independently drain each run's attempts."""

    cursor: str | None = Field(
        default=None, description="Previous next_cursor with unchanged selection for more runs."
    )
    attempt_cursor: str | None = Field(
        default=None,
        description="A run's next_attempt_cursor with the original unchanged query filters; returns only that run's next attempts. Cannot combine with cursor.",
    )
    attempt_page_size: int = Field(default=50, ge=1, le=200)
    max_response_bytes: int = Field(default=4_000_000, ge=1024, le=32_000_000)

    @model_validator(mode="after")
    def continuation(self) -> Self:
        """Keep independent run and attempt continuation explicit."""
        if self.cursor is not None and self.attempt_cursor is not None:
            raise ValueError("cursor and attempt_cursor are mutually exclusive")
        return self


class StatusPage(Contract):
    """Bounded current states at a fixed run-start boundary, with mutable outcome filters."""

    runs: list[JsonObject] = Field(
        description="Each run includes bounded attempts, full scoped attempt_count, warning/error counts and next_attempt_cursor. Drain that cursor independently with the original filters. Attempts include full publication_counts and up to 200 publication_ids; publication_ids_truncated marks omitted IDs. Mixed-entity attempts have unknown outcome and omit shared publication details."
    )
    next_cursor: str | None = None
    consistency: Literal["current_states_start_boundary"] = Field(
        default="current_states_start_boundary",
        description="Runs/attempts started after the initial request are excluded. States and counts are current; state filters may change membership between pages. Drain each run's next_attempt_cursor independently with the same filters.",
    )
    notices: list[str] = Field(default_factory=list)


class EventQuery(ExecutionFilter):
    """Read a bounded event snapshot or catch up after an opaque resume cursor."""

    since: AwareDatetime | None = Field(
        default=None,
        description="Inclusive lower bound on event occurrence time (occurred_at); requires a timezone.",
    )
    until: AwareDatetime | None = Field(
        default=None,
        description="Exclusive upper bound on event occurrence time (occurred_at); requires a timezone and must follow since.",
    )
    max_response_bytes: int = Field(
        default=4_000_000,
        ge=1024,
        le=32_000_000,
        description="Complete JSON response bound; reduce page_size or increase this bound on a size error.",
    )
    steps: list[Name] = Field(default_factory=list)
    operations: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(
        default_factory=list
    )
    categories: list[ErrorCategory] = Field(default_factory=list)
    severity: SeverityName = Field(default="info", description="Minimum event severity")
    tail: Annotated[StrictInt, Field(ge=0)] | Literal["all"] | None = Field(
        default=None,
        description="Initial latest-N selection; all selects all retained matches, zero initializes a resume position without events. Default is latest 50, or all when date bounds are supplied. Cannot combine with cursor or resume.",
    )
    cursor: str | None = Field(
        default=None,
        max_length=4096,
        description="Previous next_cursor to drain the fixed snapshot with identical filters; cannot combine with tail or resume.",
    )
    resume: str | None = Field(
        default=None,
        max_length=4096,
        description="Previous resume_cursor to catch up with later committed events using identical filters; cannot combine with tail or cursor.",
    )

    @field_validator("steps", "operations", "categories", mode="after")
    @classmethod
    def normalize_event_values[T: str](cls, values: list[T]) -> list[T]:
        """Make event-specific arrays order-independent and duplicate-free."""
        return sorted(set(values))

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        """Keep initial selection and continuation mutually exclusive."""
        if sum(value is not None for value in (self.tail, self.cursor, self.resume)) > 1:
            raise ValueError("tail, cursor and resume are mutually exclusive")
        return self

    @property
    def initial_tail(self) -> int | Literal["all"]:
        """Resolve defaults without including selection controls in filter identity."""
        if self.tail is not None:
            return self.tail
        return "all" if self.since is not None or self.until is not None else 50

    def filters(self) -> JsonObject:
        """Return only semantic filters for scope-bound continuation."""
        return self.model_dump(
            mode="json", exclude={"page_size", "tail", "cursor", "resume", "max_response_bytes"}
        )


class LocalEventQuery(EventQuery):
    """Add trusted-local numeric positioning and blocking viewing options."""

    after_event_id: int | None = Field(default=None, ge=0)
    follow: bool = False

    @model_validator(mode="after")
    def validate_local_selection(self) -> Self:
        """Reject conflicting numeric starts and finite bounds on blocking follows."""
        if self.after_event_id is not None and any(
            value is not None for value in (self.tail, self.cursor, self.resume)
        ):
            raise ValueError("after_event_id cannot be combined with tail, cursor or resume")
        if self.follow and (self.until is not None or self.cursor is not None):
            raise ValueError("follow cannot be combined with until or snapshot cursor")
        return self

    @override
    def filters(self) -> JsonObject:
        """Exclude local reader controls from semantic filter identity."""
        return {
            name: value
            for name, value in super().filters().items()
            if name not in {"after_event_id", "follow"}
        }


class EventNotice(Contract):
    """Describe scoped evidence limitations without exposing unselected data."""

    code: Literal["retention_gap", "recording_level", "target_attribution"]
    message: str
    details: JsonObject = Field(default_factory=dict)


class EventBatch(Contract):
    """Return one bounded snapshot page without exposing global stream boundaries."""

    schema_version: Literal[1] = 1
    events: list[JsonObject]
    next_cursor: str | None = Field(
        default=None,
        description="Pass as cursor with unchanged filters until null to finish this fixed snapshot.",
    )
    resume_cursor: str | None = Field(
        default=None,
        description="After draining the snapshot, retain this token and supply as resume for a later catch-up request; this never waits or subscribes.",
    )
    notices: list[EventNotice] = Field(
        default_factory=list,
        description="Evidence limitations such as retention gaps or recording thresholds; absence of events does not establish absence of activity.",
    )


class EventPosition(Contract):
    """Hold private, versioned snapshot or stream position inside protected tokens."""

    version: Literal[1] = 1
    kind: Literal["snapshot", "stream"]
    generation: UUID
    fingerprint: str
    last: int = Field(ge=0)
    horizon: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_boundary(self) -> Self:
        """Ensure snapshot positions are bounded and resume positions remain open."""
        if self.kind == "snapshot":
            if self.horizon is None or self.last > self.horizon:
                raise ValueError("snapshot requires a horizon at or after its position")
        elif self.horizon is not None:
            raise ValueError("stream positions cannot freeze a future horizon")
        return self


class ViewerRecord(Contract):
    """Frame one flushed NDJSON record for command-line event viewing."""

    schema_version: Literal[1] = 1
    type: Literal["event", "checkpoint", "notice", "end", "error"]
    data: JsonObject
