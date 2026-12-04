"""Verify bounded optional metric extensions before dashboard aggregation."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from pydantic import ValidationError
import pytest

from audre.analytics.contracts import (
    AggregationContext,
    AnalyticsRecord,
    AnalyticsRequest,
    MetricAccumulator,
    MetricDefinition,
    MetricPoint,
    MetricResult,
)
from audre.analytics.providers import ProviderAggregation
from audre.domain.contracts import AttemptId, RunId, StoredRecord
from audre.presentation.contracts import SchemaContext
from .test_presentation import SampleProvider


@pytest.fixture
def record() -> StoredRecord:
    """Supply a detached source record without database, web or collector dependencies."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return StoredRecord(
        id=1,
        entity="example",
        target="one",
        source_identity="one",
        retrieved_at=now,
        first_published_at=now,
        content_changed_at=now,
        run_id=RunId(value=UUID(int=1)),
        attempt_id=AttemptId(value=UUID(int=2)),
        profile="fixture",
        plan="collect",
        payload={},
    )


@pytest.fixture
def schema() -> SchemaContext:
    """Supply an immutable generic schema context for the optional metric example."""
    return SchemaContext(entity="example", schema_version="1", payload_schema={"type": "object"})


class ReadingTotal:
    """An independent constant-state metric over explicitly observed numeric readings."""

    def __init__(self, fail: bool = False) -> None:
        self.total: float = 0.0
        self.eligible: int = 0
        self.fail: bool = fail

    def add(self, records: Sequence[AnalyticsRecord]) -> None:
        """Exclude absent/null readings and retain observed zero as an eligible value."""
        for item in records:
            if self.fail and item.record.payload.get("fail"):
                raise RuntimeError("private-source-payload")
            value = item.record.payload.get("reading")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self.total += value
                self.eligible += 1
            item.record.payload["unwanted_mutation"] = True

    def finish(self) -> Sequence[MetricResult]:
        """No eligible values means unavailable rather than an invented observed zero."""
        return [
            MetricResult(
                name="reading_total",
                value=self.total if self.eligible else None,
                eligible_records=self.eligible,
            )
        ]


class ReadingProvider(SampleProvider):
    """Declare a standalone metric without implementing a presentation adapter."""

    metrics: list[MetricDefinition] = [
        MetricDefinition(
            name="reading_total",
            label="Observed reading total",
            unit="units",
            missing_policy="exclude",
            description="Sum explicit numeric readings; omit absent and null readings.",
        )
    ]

    def __init__(self, fail: bool = False) -> None:
        self.fail: bool = fail

    def accumulator(self, context: AggregationContext) -> MetricAccumulator:
        """Each request owns fresh bounded numeric state."""
        del context
        return ReadingTotal(self.fail)


def test_custom_metric_values_are_independent_and_detached(
    record: StoredRecord, schema: SchemaContext
) -> None:
    """A pure accumulator sees supported records and cannot alter generic source values."""
    context = AggregationContext(request=AnalyticsRequest(entity="example"), watermark=1)
    aggregation = ProviderAggregation(ReadingProvider(), context)
    batch = [
        AnalyticsRecord(
            record=record.model_copy(update={"payload": payload}),
            schema_context=schema,
            kind="record",
        )
        for payload in ({"reading": 0}, {"reading": 2.5}, {"reading": None}, {})
    ]
    aggregation.add(batch)
    result = aggregation.finish()
    assert result.metrics[0].value == 2.5 and result.metrics[0].eligible_records == 2
    assert result.supported_records == 4 and not result.unavailable
    assert all("unwanted_mutation" not in item.record.payload for item in batch)
    assert ProviderAggregation(ReadingProvider(), context).finish().metrics[0].value is None


def test_failed_accumulator_drops_partial_metrics(
    record: StoredRecord, schema: SchemaContext, caplog: pytest.LogCaptureFixture
) -> None:
    """A failure after a successful batch cannot expose a partial sum as a complete value."""
    aggregation = ProviderAggregation(
        ReadingProvider(fail=True),
        AggregationContext(request=AnalyticsRequest(entity="example"), watermark=1),
    )
    aggregation.add(
        [
            AnalyticsRecord(
                record=record.model_copy(update={"payload": {"reading": 100}}),
                schema_context=schema,
                kind="record",
            )
        ]
    )
    aggregation.add(
        [
            AnalyticsRecord(
                record=record.model_copy(update={"payload": {"fail": True}}),
                schema_context=schema,
                kind="record",
            )
        ]
    )
    result = aggregation.finish()
    assert result.unavailable and result.metrics == [] and result.notice
    assert "private-source-payload" not in caplog.text


def test_unsupported_schema_and_basic_provider_remain_valid(
    record: StoredRecord, schema: SchemaContext
) -> None:
    """Unknown schemas stay outside optional metrics; basic classification needs no accumulator."""
    context = AggregationContext(request=AnalyticsRequest(entity="example"), watermark=1)
    aggregation = ProviderAggregation(ReadingProvider(), context)
    unsupported = schema.model_copy(update={"schema_version": "2"})
    aggregation.add([AnalyticsRecord(record=record, schema_context=unsupported, kind="record")])
    result = aggregation.finish()
    assert result.unsupported_records == 1 and result.supported_records == 0 and result.notice
    assert result.metrics[0].value is None
    assert ProviderAggregation(SampleProvider(), context).finish().metrics == []
    assert ProviderAggregation(None, context).finish().metrics == []


def test_metric_batches_are_bounded(record: StoredRecord, schema: SchemaContext) -> None:
    """An execution-layer batching error cannot deliver an unbounded payload list to plugins."""
    aggregation = ProviderAggregation(
        ReadingProvider(),
        AggregationContext(request=AnalyticsRequest(entity="example"), watermark=0),
    )
    item = AnalyticsRecord(record=record, schema_context=schema, kind="record")
    with pytest.raises(ValueError, match="300"):
        aggregation.add([item] * 301)


@pytest.mark.parametrize(
    "values",
    [
        {"value": float("nan")},
        {"value": float("inf")},
        {"eligible_records": -1},
        {"points": [{"at": "2026-01-01T00:00:00Z", "value": 1}] * 1001},
        {"points": [{"at": "2026-01-01T00:00:00Z", "value": 1}] * 2},
    ],
)
def test_metric_result_rejects_unbounded_or_ambiguous_values(values: dict[str, object]) -> None:
    """Invalid numbers and series cannot reach a chart or masquerade as valid results."""
    with pytest.raises(ValidationError):
        MetricResult.model_validate({"name": "total", "eligible_records": 1, **values})


def test_scalar_and_series_are_mutually_exclusive() -> None:
    """One named result has an unambiguous representation."""
    with pytest.raises(ValidationError):
        MetricResult(
            name="total",
            eligible_records=1,
            value=1,
            points=[MetricPoint(at=datetime(2026, 1, 1, tzinfo=UTC), value=1)],
        )


@pytest.mark.parametrize(
    "values",
    [
        {"cursor": "anything"},
        {"bucket": "year"},
        {"since": "2026-01-01"},
        {"since": "2026-02-01T00:00:00Z", "until": "2026-01-01T00:00:00Z"},
    ],
)
def test_analytics_query_does_not_accept_browse_pagination(values: dict[str, object]) -> None:
    """Dashboard scope is explicit and does not accidentally aggregate one browse page."""
    with pytest.raises(ValidationError):
        AnalyticsRequest.model_validate({"entity": "example", **values})
