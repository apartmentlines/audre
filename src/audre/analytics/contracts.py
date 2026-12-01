"""Define source classification without depending on display adapters."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal, Protocol, Self, runtime_checkable

from pydantic import AwareDatetime, Field, field_validator, model_validator

from audre.domain.browse import BrowseRequest
from audre.domain.contracts import Contract, Name, StoredRecord
from audre.presentation.contracts import RecordKind, SchemaContext


class AnalyticsProvider(Protocol):
    """Classify detached records independently of presentation and HTTP."""

    @property
    def name(self) -> str:
        """Return the stable registered name."""
        ...

    def supports(self, schema: SchemaContext) -> bool:
        """Declare supported immutable schema structures."""
        ...

    def classify(self, record: StoredRecord, schema: SchemaContext) -> RecordKind:
        """Return an observed kind without formatting or database access."""
        ...


class AnalyticsWindow(Contract):
    """Select current collected records independently of browser pagination state."""

    target: str | None = Field(
        default=None,
        min_length=1,
        max_length=4096,
        description="Optional canonical target or stored alias within the selected entity; discover entity/target identities through targets.",
    )
    time_field: Literal["source_posted", "first_published", "content_changed"] = Field(
        default="source_posted",
        description="Time axis: source posting, first AUDRE publication, or latest stored content change. Freshness and feed coverage remain all-time.",
    )
    since: AwareDatetime | None = Field(
        default=None,
        description="Inclusive aware bound on time_field; records with unknown dates are excluded when bounds are supplied.",
    )
    until: AwareDatetime | None = Field(
        default=None, description="Exclusive aware bound on time_field, later than since."
    )
    bucket: Literal["day", "week", "month"] | None = Field(
        default=None,
        description="UTC calendar bucket; omit for automatic selection. Local-time display does not change the aggregation boundaries. Series are bounded to 1000 buckets; choose a coarser bucket or narrower interval if rejected.",
    )

    @field_validator("since", "until")
    @classmethod
    def utc(cls, value: datetime | None) -> datetime | None:
        """Normalize time bounds while preserving explicit timestamp meaning."""
        return value.astimezone(UTC) if value is not None else None

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        """Use the same half-open interval validation as the record browser."""
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError("since must precede until")
        return self


class AnalyticsRequest(AnalyticsWindow):
    """Select a local all-entity or entity-specific analytics scope."""

    entity: Name | None = None

    def selection(self) -> BrowseRequest:
        """Build a storage selection without carrying cursors, focus or thread limits."""
        if self.entity is None:
            raise ValueError("Select an entity before browsing records")
        return BrowseRequest(
            entity=self.entity,
            target=self.target,
            time_field=self.time_field,
            since=self.since,
            until=self.until,
            view="chronological",
        )


class MetricDefinition(Contract):
    """Describe the actual measure, unit and missing-value rule of an optional provider."""

    name: Name
    label: str = Field(min_length=1, max_length=200)
    unit: str = Field(min_length=1, max_length=80)
    missing_policy: Literal["exclude", "unavailable"]
    description: str = Field(min_length=1, max_length=1000)


class MetricPoint(Contract):
    """One explicitly dated finite value in a provider-owned series."""

    at: AwareDatetime
    value: float | None = Field(allow_inf_nan=False)


class MetricResult(Contract):
    """A finite scalar or bounded series with explicit source eligibility."""

    name: Name
    value: float | None = Field(default=None, allow_inf_nan=False)
    points: list[MetricPoint] = Field(default_factory=list, max_length=1000)
    eligible_records: int = Field(ge=0)

    @model_validator(mode="after")
    def valid_series(self) -> Self:
        """Disallow ambiguous scalar/series results and duplicate or unordered timestamps."""
        if self.points and self.value is not None:
            raise ValueError("choose a scalar or a series")
        if any(left.at >= right.at for left, right in zip(self.points, self.points[1:])):
            raise ValueError("metric points must have strictly increasing timestamps")
        return self


class AggregationContext(Contract):
    """Describe the coherent request without giving extensions database or HTTP handles."""

    request: AnalyticsRequest
    watermark: int = Field(ge=0)


class AnalyticsRecord(Contract):
    """Supply detached source data, immutable schema context and independent classification."""

    record: StoredRecord
    schema_context: SchemaContext
    kind: RecordKind


class MetricAccumulator(Protocol):
    """Accept batches of at most 300 selected records without retaining source payloads."""

    def add(self, records: Sequence[AnalyticsRecord]) -> None:
        """Accumulate bounded numeric state from supported source observations."""
        ...

    def finish(self) -> Sequence[MetricResult]:
        """Return registered measures, never HTML, SQL or transport responses."""
        ...


@runtime_checkable
class AggregatingProvider(AnalyticsProvider, Protocol):
    """Optionally add source-specific metrics without burdening display-only adapters."""

    @property
    def metrics(self) -> Sequence[MetricDefinition]:
        """Declare names, labels, units and missing-data meaning before aggregation."""
        ...

    def accumulator(self, context: AggregationContext) -> MetricAccumulator:
        """Create per-request, bounded numeric state without performing I/O."""
        ...
