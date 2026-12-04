"""Check analytics with independent numerical expectations and committed local fixtures."""

from __future__ import annotations

from typing import override

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import sqlite3
from threading import Event
from collections.abc import Sequence

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from audre.analytics.contracts import AnalyticsRequest
from audre.analytics.discussion import DiscussionProvider
from audre.analytics.service import AnalyticsService
from audre.domain.browse import BrowseError
from audre.domain.contracts import PresentationBinding, StoredRecord
from audre.presentation.contracts import SchemaContext, RecordKind
from audre.presentation.registry import PresentationRegistry
from audre.storage.materialization import RecordMaterializer
from audre.storage.database import Database
from audre.storage.tables import (
    EntityRow,
    EntitySchemaRow,
    FeedTrackingRow,
    GrantRow,
    PublicationRow,
    RecordObservationRow,
    RecordRow,
    RevisionRow,
    UserRow,
)
from .browse_support import BrowseFixture
from .test_analytics_contracts import ReadingProvider


@pytest.fixture
def data(database: Database) -> BrowseFixture:
    """Publish through real schema and identity validation in migrated file-backed SQLite."""
    return BrowseFixture(database)


def test_generic_counts_recollections_missing_dates_and_time_fields(data: BrowseFixture) -> None:
    """Three current identities remain three after recollection; source and publication axes differ."""
    jan1 = datetime(2026, 1, 1, tzinfo=UTC)
    first = data.now
    data.publish(
        [
            data.record("a", posted=jan1),
            data.record("b", posted=jan1 + timedelta(days=2)),
            data.record("unknown"),
        ]
    )
    data.now += timedelta(days=2)
    data.publish([data.record("a", posted=jan1, content="Changed"), data.record("unknown")])
    service = AnalyticsService(data.database, data.entities)
    result = service.query(AnalyticsRequest(entity="discussion"))
    assert result.records == 3
    assert result.unknown_source_dates == result.unknown_selected_dates == 1
    assert (result.source_start, result.source_end) == (jan1, jan1 + timedelta(days=2))
    assert [value.records for value in result.series] == [1, 0, 1]
    assert result.latest_publication == data.now
    assert result.feeds == []
    first_collected = service.query(
        AnalyticsRequest(entity="discussion", time_field="first_published")
    )
    assert first_collected.records == 3 and first_collected.unknown_selected_dates == 0
    assert [value.records for value in first_collected.series] == [3]
    assert first_collected.series[0].start == first
    changed = service.query(AnalyticsRequest(entity="discussion", time_field="content_changed"))
    assert [value.records for value in changed.series] == [2, 0, 1]
    assert changed.unknown_source_dates == 1


def test_half_open_dates_target_and_empty_intervals(data: BrowseFixture) -> None:
    """Explicit instants clip edge buckets; unrelated targets and unknown dates do not enter totals."""
    start = datetime(2026, 1, 1, 12, tzinfo=UTC)
    end = start + timedelta(days=2)
    data.publish(
        [
            data.record("before", posted=start - timedelta(microseconds=1)),
            data.record("start", posted=start),
            data.record("inside", posted=end - timedelta(microseconds=1)),
            data.record("end", posted=end),
            data.record("unknown"),
            data.record("other", target="two", posted=start),
        ]
    )
    service = AnalyticsService(data.database, data.entities)
    request = AnalyticsRequest(entity="discussion", target="one", since=start, until=end)
    result = service.query(request)
    assert result.records == 2 and result.unknown_selected_dates == 0
    assert [bucket.records for bucket in result.series] == [1, 0, 1]
    assert result.series[0].start == start and result.series[-1].end == end
    assert any("unknown source dates are excluded" in notice for notice in result.notices)
    empty = service.query(request.model_copy(update={"target": "absent"}))
    assert empty.records == 0 and empty.source_start is None and empty.latest_publication is None
    assert [bucket.records for bucket in empty.series] == [0, 0, 0]


@pytest.mark.parametrize(
    ("bucket", "since", "until", "labels", "counts"),
    [
        ("week", "2025-12-28", "2026-01-06", ["2025-12-22", "2025-12-29", "2026-01-05"], [1, 3, 1]),
        ("month", "2025-12-28", "2026-02-01", ["2025-12", "2026-01"], [3, 2]),
    ],
)
def test_monday_and_calendar_month_boundaries(
    data: BrowseFixture,
    bucket: str,
    since: str,
    until: str,
    labels: list[str],
    counts: list[int],
) -> None:
    """Sunday/Monday and year/month transitions have fixed hand-counted expectations."""
    dates = ["2025-12-28", "2025-12-29", "2025-12-31", "2026-01-01", "2026-01-05"]
    data.publish(
        [
            data.record(str(index), posted=datetime.fromisoformat(value).replace(tzinfo=UTC))
            for index, value in enumerate(dates)
        ]
    )
    request = AnalyticsRequest.model_validate(
        dict(
            entity="discussion",
            bucket=bucket,
            since=since + "T00:00:00Z",
            until=until + "T00:00:00Z",
        )
    )
    result = AnalyticsService(data.database, data.entities).query(request)
    assert [value.label for value in result.series] == labels
    assert [value.records for value in result.series] == counts
    assert result.series[0].start == request.since and result.series[-1].end == request.until


@pytest.mark.parametrize(
    ("days", "expected"), [(90, "day"), (91, "week"), (730, "week"), (731, "month")]
)
def test_automatic_bucket_selection(data: BrowseFixture, days: int, expected: str) -> None:
    """Explicit empty ranges still select a deterministic appropriate calendar scale."""
    result = AnalyticsService(data.database, data.entities).query(
        AnalyticsRequest(
            entity="discussion",
            since=data.now,
            until=data.now + timedelta(days=days),
        )
    )
    assert result.bucket == expected and result.series and result.records == 0


def test_empty_unknown_dates_and_bucket_limit(data: BrowseFixture) -> None:
    """No inferred chart dates; at most 1000 displayed intervals including empty ones."""
    service = AnalyticsService(data.database, data.entities)
    request = AnalyticsRequest(entity="discussion")
    assert service.query(request).series == []
    data.publish([data.record("unknown")])
    unknown = service.query(request)
    assert unknown.series == [] and unknown.unknown_selected_dates == 1
    assert service.query(request.model_copy(update={"since": data.now})).series == []
    exact = request.model_copy(
        update={"since": data.now, "until": data.now + timedelta(days=1000), "bucket": "day"}
    )
    assert len(service.query(exact).series) == 1000
    with pytest.raises(BrowseError, match="coarser bucket"):
        service.query(exact.model_copy(update={"until": data.now + timedelta(days=1001)}))
    with pytest.raises(BrowseError) as missing:
        service.query(AnalyticsRequest(entity="not_here"))
    assert missing.value.kind == "missing"


def test_freshness_empty_feeds_and_pagination(data: BrowseFixture) -> None:
    """Feed boundaries are scoped, bounded, complete across pages and invalidated by publication."""
    for index in range(101):
        data.publish([], empty_target=f"target-{index:03}")
    service = AnalyticsService(data.database, data.entities)
    request = AnalyticsRequest(entity="discussion")
    first = service.query(request)
    assert first.records == 0 and first.latest_publication == data.now
    assert len(first.feeds) == 100 and first.next_feed_cursor is not None
    second = service.query(request, feed_cursor=first.next_feed_cursor)
    assert len(second.feeds) == 1 and second.next_feed_cursor is None
    assert {value.target for value in first.feeds + second.feeds} == {
        f"target-{i:03}" for i in range(101)
    }
    assert all(
        value.last_completed_run == data.now and value.newest_source_time is None
        for value in first.feeds + second.feeds
    )
    selected = service.query(
        request.model_copy(update={"target": "target-001", "since": data.now + timedelta(days=1)})
    )
    assert len(selected.feeds) == 1 and selected.latest_publication == data.now
    with pytest.raises(BrowseError, match="Invalid feed cursor"):
        service.query(
            request.model_copy(update={"target": "target-001"}), feed_cursor=first.next_feed_cursor
        )
    with pytest.raises(BrowseError, match="Invalid feed cursor"):
        service.query(request, feed_cursor="x" * 4097)
    data.now += timedelta(days=1)
    data.publish([], empty_target="target-001")
    with pytest.raises(BrowseError) as stale:
        service.query(request, feed_cursor=first.next_feed_cursor)
    assert stale.value.kind == "stale"


def test_analytics_coherent_snapshot(data: BrowseFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """A coordinated concurrent publication cannot mix chart counts and freshness boundaries."""
    with sqlite3.connect(str(data.database.engine.url.database)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    data.publish([data.record("a", posted=data.now)], empty_target="empty")
    initial = data.now
    service = AnalyticsService(data.database, data.entities)
    captured, release = Event(), Event()
    watermark = service.browse.catalog.watermark

    def coordinated(session: Session, entity: str) -> int:
        """Pause the first reader after its snapshot exists, without timing sleeps."""
        result = watermark(session, entity)
        if not captured.is_set():
            captured.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(service.browse.catalog, "watermark", coordinated)
    request = AnalyticsRequest(entity="discussion")
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.view, request)
        try:
            assert captured.wait(10)
            data.now += timedelta(days=1)
            data.publish([data.record("b", posted=data.now)], empty_target="empty")
        finally:
            release.set()
        original_view = future.result(timeout=10)
        original = original_view.dashboard
    assert original_view.summary.records == original.records
    assert original_view.summary.watermark == original.watermark
    assert original.records == sum(value.records for value in original.series) == 1
    assert original.latest_publication == original.feeds[0].last_completed_run == initial
    fresh_view = service.view(request)
    fresh = fresh_view.dashboard
    assert fresh_view.summary.records == fresh.records
    assert fresh_view.summary.watermark == fresh.watermark
    assert fresh.records == sum(value.records for value in fresh.series) == 2
    assert fresh.latest_publication == fresh.feeds[0].last_completed_run == data.now
    assert fresh.watermark > original.watermark


def test_generic_analytics_read_only_without_payload_materialization(data: BrowseFixture) -> None:
    """Metadata aggregates load no ORM record payloads and leave every durable table unchanged."""
    data.publish([data.record(str(index), posted=data.now) for index in range(601)])
    tables = [
        EntityRow,
        EntitySchemaRow,
        FeedTrackingRow,
        GrantRow,
        PublicationRow,
        RecordObservationRow,
        RecordRow,
        RevisionRow,
        UserRow,
    ]
    with data.database.read() as session:
        before = {
            table.__tablename__: list(session.execute(select(table.__table__)).mappings())
            for table in tables
        }
    loaded: list[int] = []

    def observed(row: RecordRow, context: object) -> None:
        """Count actual record materialization, not merely SQL query invocations."""
        del context
        loaded.append(row.id)

    event.listen(RecordRow, "load", observed)
    try:
        result = AnalyticsService(data.database).query(AnalyticsRequest(entity="discussion"))
    finally:
        event.remove(RecordRow, "load", observed)
    assert result.records == 601 and result.series[0].records == 601 and loaded == []
    classified = AnalyticsService(data.database, data.entities).query(
        AnalyticsRequest(entity="discussion")
    )
    assert classified.posts == 601 and classified.discussion is not None
    with data.database.read() as session:
        after = {
            table.__tablename__: list(session.execute(select(table.__table__)).mappings())
            for table in tables
        }
    assert before == after


def test_observed_discussion_cohort_exact_statistics(data: BrowseFixture) -> None:
    """Selected posts have 0, 1, 2 and 9 comments, including replies and explicit-root fragments."""
    post_date = data.now - timedelta(days=7)
    comment_date = data.now - timedelta(days=1)
    records = [data.record(f"p{i}", posted=post_date) for i in range(4)]
    records.append(
        data.record("one", kind="comment", parent=data.identity("p1"), posted=comment_date)
    )
    records.extend(
        [
            data.record("two", kind="comment", parent=data.identity("p2"), posted=comment_date),
            data.record(
                "reply", kind="reply", parent=data.identity("two", "comment"), posted=comment_date
            ),
        ]
    )
    records.extend(
        data.record(f"nine{i}", kind="comment", parent=data.identity("p3"), posted=comment_date)
        for i in range(7)
    )
    records.extend(
        [
            data.record(
                "fragment",
                kind="comment",
                parent=data.identity("missing", "comment"),
                root=data.identity("p3"),
                unavailable=True,
                posted=comment_date,
            ),
            data.record(
                "fragment_reply",
                kind="reply",
                parent=data.identity("fragment", "comment"),
                posted=comment_date,
            ),
            data.record(
                "orphan",
                kind="comment",
                parent=data.identity("lost", "comment"),
                root=data.identity("lost_post"),
                unavailable=True,
                posted=comment_date,
            ),
            data.record("other", target="two", posted=post_date),
        ]
    )
    data.publish(records)
    data.publish([records[4]])
    result = AnalyticsService(data.database, data.entities).query(
        AnalyticsRequest(
            entity="discussion",
            target="one",
            since=post_date,
            until=post_date + timedelta(days=1),
        )
    )
    assert result.records == result.posts == 4 and result.comments == result.unclassified == 0
    assert result.discussion is not None
    assert (result.discussion.posts, result.discussion.comments) == (4, 12)
    assert result.discussion.mean == 3 and result.discussion.median == 1.5
    assert [value.posts for value in result.discussion.distribution] == [1, 2, 1, 0, 0]
    assert result.series[0].posts == 4 and result.series[0].comments == 0
    assert result.orphan_comments == 0
    all_dates = AnalyticsService(data.database, data.entities).query(
        AnalyticsRequest(entity="discussion", target="one")
    )
    assert all_dates.posts == 4 and all_dates.comments == 13 and all_dates.orphan_comments == 1
    assert all_dates.discussion == result.discussion
    comments_only = AnalyticsService(data.database, data.entities).query(
        AnalyticsRequest(
            entity="discussion",
            target="one",
            since=comment_date,
        )
    )
    assert (
        comments_only.posts == 0
        and comments_only.comments == 13
        and comments_only.orphan_comments == 1
    )
    assert comments_only.discussion is not None
    assert comments_only.discussion.mean is None and comments_only.discussion.median is None
    assert [value.posts for value in comments_only.discussion.distribution] == [0, 0, 0, 0, 0]


def test_discussion_unknown_schema_unknown_date_and_empty_cohort(data: BrowseFixture) -> None:
    """Unsupported stored schema stays unclassified even when current config uses a supported version."""
    data.publish(
        [
            data.record("known"),
            data.record("unknown_date_comment", kind="comment", parent=data.identity("known")),
        ]
    )
    data.entity.schema_version = "4"
    data.publish([data.record("unsupported", posted=data.now)])
    data.entity.schema_version = "3"
    service = AnalyticsService(data.database, data.entities)
    result = service.query(AnalyticsRequest(entity="discussion"))
    assert (result.records, result.posts, result.comments, result.unclassified) == (3, 1, 1, 1)
    assert result.unknown_selected_dates == 2 and result.series[0].unclassified == 1
    assert result.discussion is not None and result.discussion.mean == result.discussion.median == 1
    bounded = service.query(AnalyticsRequest(entity="discussion", since=data.now))
    assert bounded.posts == bounded.comments == 0 and bounded.unclassified == 1
    assert bounded.discussion is not None and bounded.discussion.mean is None
    empty = service.query(AnalyticsRequest(entity="discussion", target="missing"))
    assert empty.records == empty.posts == empty.comments == empty.unclassified == 0
    assert (
        empty.discussion is not None
        and empty.discussion.posts == 0
        and empty.discussion.median is None
    )


class FailingDiscussion(DiscussionProvider):
    """Raise after earlier successful classification to test all-or-nothing derived measures."""

    @override
    def classify(self, record: StoredRecord, schema: SchemaContext) -> RecordKind:
        """Payload failures must never appear in logs or become partial successful totals."""
        if record.payload.get("content") == "fail-classification-secret":
            raise RuntimeError("fail-classification-secret")
        return super().classify(record, schema)


class DiscussionReadings(ReadingProvider):
    """Add a metric independently of the selected formatter and discussion classifier."""

    @override
    def supports(self, schema: SchemaContext) -> bool:
        """Use the controlled discussion schema, without a display implementation."""
        return schema.schema_version == "3"

    @override
    def classify(self, record: StoredRecord, schema: SchemaContext) -> RecordKind:
        """Keep optional numeric calculations independent of basic kind interpretation."""
        return DiscussionProvider("test_readings", "3").classify(record, schema)


class FailingReadingClassification(DiscussionReadings):
    """Show that custom metrics cannot consume a failed kind as if it were known."""

    @override
    def classify(self, record: StoredRecord, schema: SchemaContext) -> RecordKind:
        """Fail on a later selected record after earlier successful measurements."""
        return FailingDiscussion("failing_readings", "3").classify(record, schema)


def test_classification_failure_invalidates_dependent_custom_metrics(data: BrowseFixture) -> None:
    """An accumulator receiving kind inputs must not expose metrics based on substituted kinds."""
    records = [
        data.record("ok", posted=data.now),
        data.record("failure", content="fail-classification-secret", posted=data.now),
    ]
    records[0].payload["reading"] = 5
    data.entity.payload_schema["additionalProperties"] = True
    data.publish(records)
    registry = PresentationRegistry.builtins()
    registry.analytics.register("failing_readings", FailingReadingClassification())
    data.entity.presentation = PresentationBinding(analytics="failing_readings")
    result = AnalyticsService(data.database, data.entities, registry).query(
        AnalyticsRequest(entity="discussion")
    )
    assert result.records == 2 and result.provider.unavailable and result.provider.metrics == []


def test_failed_classification_omits_derived_totals(
    data: BrowseFixture, caplog: pytest.LogCaptureFixture
) -> None:
    """A late provider failure preserves generic counts, never exposing a successful prefix."""
    data.publish(
        [
            data.record("first", posted=data.now),
            data.record("failure", posted=data.now, content="fail-classification-secret"),
        ]
    )
    registry = PresentationRegistry.builtins()
    registry.analytics.register("failing", FailingDiscussion("failing", "3"))
    data.entity.presentation = PresentationBinding(site="facebook", analytics="failing")
    result = AnalyticsService(data.database, data.entities, registry).query(
        AnalyticsRequest(entity="discussion")
    )
    assert result.records == result.series[0].records == 2
    assert result.posts is result.comments is result.unclassified is result.discussion is None
    assert result.series[0].posts is result.series[0].comments is None
    assert any("classification unavailable" in value for value in result.notices)
    assert "fail-classification-secret" not in caplog.text


@pytest.mark.parametrize("fail", [False, True])
def test_optional_metrics_are_independent_and_scoped(data: BrowseFixture, fail: bool) -> None:
    """Explicit optional providers work with a generic formatter; failed sums cannot survive."""
    records = [data.record(str(index), posted=data.now) for index in range(4)]
    records[0].payload["reading"] = 0
    records[1].payload["reading"] = 2.5
    records[2].payload["reading"] = None
    records[3].payload["fail"] = True
    data.entity.payload_schema["additionalProperties"] = True
    data.publish(records)
    registry = PresentationRegistry.builtins()
    registry.analytics.register("readings", DiscussionReadings(fail))
    data.entity.presentation = PresentationBinding(adapter="generic", analytics="readings")
    result = AnalyticsService(data.database, data.entities, registry).query(
        AnalyticsRequest(entity="discussion")
    )
    assert result.records == result.posts == 4 and result.discussion is not None
    assert result.provider.unavailable == fail
    if fail:
        assert result.provider.metrics == [] and any(
            "Additional source metrics unavailable" in value for value in result.notices
        )
    else:
        assert (
            result.provider.metrics[0].value == 2.5
            and result.provider.metrics[0].eligible_records == 2
        )
    with data.database.read() as session:
        assert all(
            "unwanted_mutation" not in row.payload for row in session.scalars(select(RecordRow))
        )


def test_large_discussion_uses_bounded_payload_and_relationship_batches(
    data: BrowseFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An exact 1205-reply aggregate uses bounded scans and no per-comment queries."""
    data.publish(
        [data.record("root", posted=data.now)]
        + [
            data.record(
                str(index),
                kind="reply",
                parent=data.identity("root"),
                posted=data.now + timedelta(days=1),
            )
            for index in range(1205)
        ]
    )
    batches: list[int] = []
    materialize = RecordMaterializer.records

    def counted(session: Session, rows: Sequence[RecordRow]) -> list[StoredRecord]:
        """Observe actual payload batches on the standard materialization boundary."""
        batches.append(len(rows))
        return materialize(session, rows)

    monkeypatch.setattr(RecordMaterializer, "records", counted)
    statements: list[str] = []

    def queried(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        """Count SQL operations independently of wall-clock execution speed."""
        del connection, context, cursor, executemany, parameters
        statements.append(statement)

    event.listen(data.database.engine, "before_cursor_execute", queried)
    try:
        result = AnalyticsService(data.database, data.entities).query(
            AnalyticsRequest(
                entity="discussion",
                since=data.now,
                until=data.now + timedelta(days=1),
            )
        )
    finally:
        event.remove(data.database.engine, "before_cursor_execute", queried)
    assert batches == [300, 300, 300, 300, 6]
    assert len(statements) <= 35
    assert result.records == result.posts == 1 and result.comments == 0
    assert (
        result.discussion is not None and result.discussion.mean == result.discussion.median == 1205
    )
    assert [value.posts for value in result.discussion.distribution] == [0, 0, 0, 0, 1]


def test_all_distribution_boundaries(data: BrowseFixture) -> None:
    """Exact boundary sizes distinguish all five bins and an even-sample middle pair."""
    sizes = [0, 1, 5, 6, 20, 21, 100, 101]
    records = [data.record(f"post-{index}", posted=data.now) for index in range(8)]
    for index, size in enumerate(sizes):
        records.extend(
            data.record(
                f"comment-{index}-{child}", kind="comment", parent=data.identity(f"post-{index}")
            )
            for child in range(size)
        )
    data.publish(records)
    result = AnalyticsService(data.database, data.entities).query(
        AnalyticsRequest(entity="discussion")
    )
    assert result.discussion is not None
    assert result.discussion.comments == 254 and result.discussion.mean == 31.75
    assert result.discussion.median == 13
    assert [value.posts for value in result.discussion.distribution] == [1, 2, 2, 2, 1]


def test_inconsistent_relationships_do_not_publish_partial_discussion_counts(
    data: BrowseFixture,
) -> None:
    """Cycles terminate in SQL and invalidate affected statistics without losing generic counts."""
    data.publish(
        [
            data.record("root", posted=data.now),
            data.record("a", kind="comment", parent=data.identity("root"), posted=data.now),
            data.record("b", kind="reply", parent=data.identity("a", "comment"), posted=data.now),
        ]
    )
    with data.database.transaction() as session:
        first = session.get(RecordRow, 2)
        assert first is not None
        first.parent_id = 3
        first.source_parent_identity = data.identity("b", "comment")
    result = AnalyticsService(data.database, data.entities).query(
        AnalyticsRequest(entity="discussion")
    )
    assert result.records == 3 and result.posts == 1 and result.comments == 2
    assert result.discussion is result.orphan_comments is None
    assert any("relationships are inconsistent" in value for value in result.notices)


def test_orphan_evidence_is_scoped_to_target_and_entity(data: BrowseFixture) -> None:
    """An explicit root identity from another target cannot invent a local parent post."""
    data.publish(
        [
            data.record("post", target="two", posted=data.now),
            data.record(
                "orphan",
                kind="comment",
                target="one",
                parent=data.identity("gone", "comment"),
                root=data.identity("post", target="two"),
                unavailable=True,
                posted=data.now,
            ),
        ]
    )
    result = AnalyticsService(data.database, data.entities).query(
        AnalyticsRequest(entity="discussion")
    )
    assert result.posts == 1 and result.comments == result.orphan_comments == 1
    assert result.discussion is not None and result.discussion.comments == 0
