"""Verify browsing against independent expected results in migrated file-backed SQLite."""

from __future__ import annotations

from datetime import timedelta
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from pathlib import Path
from collections.abc import Sequence
from typing import Literal

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.engine import Connection

from audre.analytics.classification import Classification, ClassificationService
from audre.presentation.contracts import SchemaContext
from audre.domain.browse import BrowseError, BrowseRequest
from audre.presentation.registry import PresentationRegistry
from audre.presentation.inspection import RecordInspection
from audre.presentation.generic import ContentPreview
from audre.storage.browse_catalog import BrowseCatalog
from audre.storage.browse import BrowseQueries
from audre.storage.database import Database
from audre.storage.tables import (
    EntityRow,
    RecordRow,
    EntitySchemaRow,
    PublicationRow,
    RecordObservationRow,
    FeedTrackingRow,
    RevisionRow,
    UserRow,
    GrantRow,
)
from audre.storage.materialization import RecordMaterializer
from audre.domain.contracts import StoredRecord
from .browse_support import BrowseFixture


@pytest.fixture
def data(database: Database) -> BrowseFixture:
    """Use actual publication and schema mechanisms with known source timestamps."""
    return BrowseFixture(database)


def test_discovery_summary_and_target_scope(data: BrowseFixture) -> None:
    """All-time source/observation evidence and classification have explicit target scope."""
    data.publish(
        [
            data.record("p", posted=data.now - timedelta(days=5)),
            data.record(
                "c", kind="comment", parent=data.identity("p"), posted=data.now - timedelta(days=4)
            ),
            data.record("r", kind="reply", parent=data.identity("c", "comment")),
            data.record("other", target="two"),
        ],
        empty_target="empty",
    )
    empty = data.entity.model_copy(
        update={"name": "configured_empty", "display_name": "A blank entity"}
    )
    classifier = ClassificationService(PresentationRegistry.builtins())
    catalog = BrowseCatalog(
        {"configured_empty": empty},
        lambda record, schema: classifier.classify(record, schema, data.entity.presentation),
    )
    with data.database.read() as session:
        tabs = catalog.tabs(session)
        assert [(tab.name, tab.configured) for tab in tabs] == [
            ("configured_empty", True),
            ("discussion", False),
        ]
        assert session.scalar(select(func.count()).select_from(EntityRow)) == 1
        catalog.require_entity(session, "configured_empty")
        with pytest.raises(BrowseError) as captured:
            catalog.require_entity(session, "missing")
        assert captured.value.kind == "missing"
        assert catalog.targets(session, "discussion").targets == ["empty", "one", "two"]
        first = catalog.targets(session, "discussion", limit=2)
        assert first.targets == ["empty", "one"] and first.next_after == "one"
        assert catalog.targets(session, "discussion", after=first.next_after).targets == ["two"]
        assert catalog.targets(session, "discussion", search="on").targets == ["one"]
        watermark = catalog.watermark(session, "discussion")
        summary = catalog.summary(session, "discussion", "one", watermark)
        assert summary.records == 3 and summary.posts == 1 and summary.comments == 2
        assert summary.unclassified == 0 and summary.unknown_source_dates == 1
        assert summary.source_start == data.now - timedelta(days=5)
        assert summary.source_end == data.now - timedelta(days=4)
        assert summary.first_observed == data.now == summary.last_observed
        feed = catalog.summary(session, "discussion", "empty", watermark)
        assert feed.records == 0 and feed.feed_only and feed.first_observed is None
        assert feed.last_observed == data.now == feed.latest_feed_boundary
        blank = catalog.summary(session, "configured_empty", None, 0)
        assert blank.records == 0 and blank.first_observed is None and blank.last_observed is None


def test_summary_cache_is_bounded_detached_and_invalidated(data: BrowseFixture) -> None:
    """Recollection updates evidence and cannot reuse a stale or mutable header."""
    catalog = BrowseCatalog(data.entities)
    first = data.publish([data.record("p")])
    with data.database.read() as session:
        summary = catalog.summary(session, "discussion", None, first.publication_id)
        assert summary.records == 1 and summary.unclassified == 1
        summary.records = 99
        assert catalog.summary(session, "discussion", None, first.publication_id).records == 1
    data.now += timedelta(days=1)
    second = data.publish([data.record("p"), data.record("q")])
    with data.database.read() as session:
        boundary = catalog.watermark(session, "discussion")
        assert boundary == second.publication_id > first.publication_id
        summary = catalog.summary(session, "discussion", None, boundary)
        assert summary.records == 2 and summary.first_observed == data.now - timedelta(days=1)
        assert summary.last_observed == data.now
        for index in range(catalog.CACHE_SIZE + 1):
            catalog.summary(session, "discussion", f"missing{index}", boundary)
    assert catalog.summary_cache_size == catalog.CACHE_SIZE


def test_empty_feed_changes_entity_watermark(data: BrowseFixture) -> None:
    """A verified empty run is a publication boundary even when no records exist."""
    result = data.publish([], empty_target="nothing")
    catalog = BrowseCatalog(data.entities)
    with data.database.read() as session:
        assert catalog.watermark(session, "discussion") == result.publication_id
        assert catalog.watermark(session, "absent") == 0
        assert catalog.targets(session, "discussion").targets == ["nothing"]


def test_header_provider_failure_never_publishes_partial_counts(data: BrowseFixture) -> None:
    """One failed classification hides the derived split while preserving generic metadata."""
    data.publish([data.record("a"), data.record("b")])

    def classify(record: StoredRecord, schema: SchemaContext) -> Classification:
        """Return one known post then a failed result to detect partial-sum mistakes."""
        del schema
        return Classification(kind="post") if record.id == 1 else Classification(unavailable=True)

    catalog = BrowseCatalog(data.entities, classify)
    with data.database.read() as session:
        summary = catalog.summary(
            session, "discussion", None, catalog.watermark(session, "discussion")
        )
    assert summary.records == 2 and summary.unknown_source_dates == 2
    assert summary.posts is None and summary.comments is None and summary.unclassified is None
    assert summary.notices


@pytest.mark.parametrize(
    ("order", "expected"), [("desc", [6, 3, 2, 1, 5, 4]), ("asc", [1, 2, 3, 6, 4, 5])]
)
@pytest.mark.parametrize("page_size", [1, 2, 4, 50])
def test_timestamp_id_order_across_all_pages(
    data: BrowseFixture, order: Literal["asc", "desc"], expected: list[int], page_size: int
) -> None:
    """Independent ID expectations catch tie and null-bucket boundary omissions."""
    data.publish(
        [
            data.record("old", posted=data.now - timedelta(days=2)),
            data.record("tie-a", posted=data.now - timedelta(days=1)),
            data.record("tie-b", posted=data.now - timedelta(days=1)),
            data.record("unknown-a"),
            data.record("unknown-b"),
            data.record("new", posted=data.now),
        ]
    )
    service = BrowseQueries(data.database)
    request = BrowseRequest(
        entity="discussion", view="chronological", order=order, page_size=page_size
    )
    found: list[int] = []
    while True:
        page = service.query(request)
        assert page.total_matches == 6
        assert len(page.records) <= page_size
        assert len(page.schemas) == 1
        found.extend(item.record.id for item in page.records)
        if page.next_cursor is None:
            break
        request.cursor = page.next_cursor
    assert found == expected


def test_sql_date_target_and_shared_timestamp_filters(data: BrowseFixture) -> None:
    """Bounds include since, exclude until and never substitute for null source dates."""
    data.publish(
        [
            data.record("a", posted=data.now - timedelta(days=1)),
            data.record("b", posted=data.now),
            data.record("null"),
            data.record("other", target="two", posted=data.now - timedelta(days=1)),
        ]
    )
    service = BrowseQueries(data.database)
    request = BrowseRequest(
        entity="discussion",
        view="chronological",
        target="one",
        since=data.now - timedelta(days=1),
        until=data.now,
    )
    page = service.query(request)
    assert [item.record.id for item in page.records] == [1] and page.total_matches == 1
    request.since, request.until = None, None
    for time_field in ("first_published", "content_changed"):
        selected = BrowseRequest(
            entity="discussion",
            view="chronological",
            target="one",
            time_field=time_field,
            since=data.now,
            until=data.now + timedelta(days=1),
        )
        assert [item.record.id for item in service.query(selected).records] == [3, 2, 1]
    result = service.view(
        BrowseRequest(entity="discussion", view="chronological", target="one", until=data.now)
    )
    assert result.page.total_matches == 1 and result.summary.records == 3
    assert result.page.watermark == result.summary.watermark


def test_cursor_changes_recollection_and_other_entity(data: BrowseFixture) -> None:
    """Only a committed observation/feed update in this entity invalidates its cursor."""
    data.publish([data.record("a"), data.record("b"), data.record("c")])
    service = BrowseQueries(data.database)
    request = BrowseRequest(entity="discussion", view="chronological", page_size=1)
    first = service.query(request)
    assert first.next_cursor
    request.cursor = first.next_cursor
    other = data.entity.model_copy(update={"name": "other"})
    data.entities["other"] = other
    data.publish([data.record("alien").model_copy(update={"entity": "other"})])
    second = service.query(request)
    assert [item.record.id for item in second.records] == [2]
    with pytest.raises(BrowseError) as captured:
        service.query(request.model_copy(update={"target": "two"}))
    assert captured.value.kind == "invalid"
    data.publish([data.record("a")])
    with pytest.raises(BrowseError) as captured:
        service.query(request)
    assert captured.value.kind == "stale"
    fresh = service.query(request.model_copy(update={"cursor": None}))
    assert fresh.watermark > first.watermark and fresh.total_matches == 3


def test_nested_matches_have_complete_deduplicated_context(data: BrowseFixture) -> None:
    """The SQL match window never removes the parent chain or inflates match counts."""
    data.publish(
        [
            data.record("root", posted=data.now - timedelta(days=10)),
            data.record(
                "older-child", kind="comment", parent=data.identity("root"), posted=data.now
            ),
            data.record(
                "newer-child",
                kind="comment",
                parent=data.identity("root"),
                posted=data.now + timedelta(hours=1),
            ),
            data.record(
                "reply",
                kind="reply",
                parent=data.identity("older-child", "comment"),
                posted=data.now + timedelta(hours=2),
            ),
            data.record("other-root", posted=data.now + timedelta(hours=1, minutes=30)),
        ]
    )
    service = BrowseQueries(data.database)
    page = service.query(BrowseRequest(entity="discussion", since=data.now, page_size=3))
    assert page.total_matches == 4 and page.next_cursor
    assert [(value.record.id, value.is_match, value.depth) for value in page.records] == [
        (1, False, 0),
        (3, True, 1),
        (2, False, 1),
        (4, True, 2),
        (5, True, 0),
    ]
    assert len({value.record.id for value in page.records}) == len(page.records)
    second = service.query(
        BrowseRequest(entity="discussion", since=data.now, page_size=3, cursor=page.next_cursor)
    )
    assert [(value.record.id, value.is_match) for value in second.records] == [
        (1, False),
        (2, True),
    ]
    ascending = service.query(BrowseRequest(entity="discussion", since=data.now, order="asc"))
    assert [value.record.id for value in ascending.records] == [1, 2, 4, 3, 5]


def test_unavailable_parent_is_a_boundary_not_a_root(data: BrowseFixture) -> None:
    """Unavailable ancestry stays explicit and is never counted as fabricated content."""
    data.publish(
        [
            data.record(
                "orphan",
                kind="comment",
                parent=data.identity("missing", "comment"),
                root=data.identity("unavailable-root"),
                unavailable=True,
                posted=data.now,
            ),
            data.record(
                "reply",
                kind="reply",
                parent=data.identity("orphan", "comment"),
                root=data.identity("unavailable-root"),
                posted=data.now,
            ),
        ]
    )
    page = BrowseQueries(data.database).query(BrowseRequest(entity="discussion"))
    assert page.total_matches == 2
    assert page.records[0].boundary and page.records[0].record.parent_status == "unavailable"
    assert page.records[1].depth == 1 and page.records[1].boundary is None


@pytest.mark.parametrize("corruption", ["cycle", "cross_target", "wrong_identity", "wrong_root"])
def test_corrupt_ancestry_fails_clearly(data: BrowseFixture, corruption: str) -> None:
    """Directly injected structural corruption cannot become plausible rendered nesting."""
    data.publish(
        [data.record("root"), data.record("child", kind="comment", parent=data.identity("root"))]
    )
    with data.database.transaction() as session:
        root, child = list(session.scalars(select(RecordRow).order_by(RecordRow.id)))
        if corruption == "cycle":
            root.parent_id, root.source_parent_identity = child.id, child.source_identity
        elif corruption == "cross_target":
            child.target = "other"
        elif corruption == "wrong_identity":
            child.source_parent_identity = "unrelated"
        else:
            child.source_root_identity = "unrelated"
    with pytest.raises(BrowseError) as captured:
        BrowseQueries(data.database).query(BrowseRequest(entity="discussion"))
    assert captured.value.kind == "corrupt"


def test_deep_ancestry_is_iterative_and_never_silently_truncated(data: BrowseFixture) -> None:
    """Deep chains retain structural depth and fail explicitly when context cannot fit."""
    records = [data.record("root")]
    parent = data.identity("root")
    for index in range(210):
        records.append(data.record(str(index), kind="comment", parent=parent))
        parent = data.identity(str(index), "comment")
    data.publish(records)
    request = BrowseRequest(entity="discussion", page_size=1)
    page = BrowseQueries(data.database, max_context_records=250).query(request)
    assert len(page.records) == 211 and page.records[-1].depth == 210
    assert sum(value.is_match for value in page.records) == 1 and page.total_matches == 211
    with pytest.raises(BrowseError) as captured:
        BrowseQueries(data.database, max_context_records=200).query(request)
    assert captured.value.kind == "limit"


def test_thread_pagination_and_focus_beyond_first_page(data: BrowseFixture) -> None:
    """Root context uses no descendant slots and focused records are selected server-side."""
    records = [data.record("root", posted=data.now - timedelta(days=100))]
    records.extend(
        data.record(
            str(index),
            kind="comment",
            parent=data.identity("root"),
            posted=data.now + timedelta(minutes=index),
        )
        for index in range(60)
    )
    data.publish(records)
    service = BrowseQueries(data.database)
    request = BrowseRequest(entity="discussion", view="thread", thread_id=31, page_size=10)
    first = service.query(request)
    assert first.records[0].record.id == 1 and not first.records[0].is_match
    assert [value.record.id for value in first.records if value.is_match] == list(range(61, 51, -1))
    assert first.total_matches == 60
    ids: list[int] = []
    while True:
        page = service.query(request)
        assert page.records[0].record.id == 1
        ids.extend(value.record.id for value in page.records if value.is_match)
        if page.next_cursor is None:
            break
        request.cursor = page.next_cursor
    assert ids == list(range(61, 1, -1))
    focused = service.query(
        BrowseRequest(entity="discussion", view="thread", thread_id=31, focus=5, page_size=10)
    )
    assert [value.record.id for value in focused.records if value.is_match] == [5, 4, 3, 2]
    root_focus = service.query(
        BrowseRequest(entity="discussion", view="thread", thread_id=31, focus=1, page_size=10)
    )
    assert [value.record.id for value in root_focus.records] == [
        value.record.id for value in first.records
    ]


def test_threads_include_root_evidence_without_fabricating_missing_parent(
    data: BrowseFixture,
) -> None:
    """An unavailable intermediate parent remains a boundary inside the collected thread."""
    data.publish(
        [
            data.record("root"),
            data.record(
                "orphan",
                kind="comment",
                parent=data.identity("missing", "comment"),
                root=data.identity("root"),
                unavailable=True,
            ),
            data.record(
                "reply",
                kind="reply",
                parent=data.identity("orphan", "comment"),
                root=data.identity("root"),
            ),
            data.record("other"),
            data.record("root", target="two"),
        ]
    )
    service = BrowseQueries(data.database)
    page = service.query(BrowseRequest(entity="discussion", view="thread", thread_id=3))
    assert [value.record.id for value in page.records] == [1, 2, 3]
    assert page.total_matches == 2
    assert page.records[1].record.parent_id is None and page.records[1].boundary
    assert page.records[2].depth == 1 and not page.notices
    for focus in (4, 5, 999):
        with pytest.raises(BrowseError) as captured:
            service.query(
                BrowseRequest(entity="discussion", view="thread", thread_id=3, focus=focus)
            )
        assert captured.value.kind == "missing"
    with pytest.raises(BrowseError):
        service.query(BrowseRequest(entity="discussion", view="thread", thread_id=3, target="two"))


def test_unavailable_root_fragments_group_only_by_full_explicit_evidence(
    data: BrowseFixture,
) -> None:
    """Distinct unavailable roots and identical external IDs in other targets stay separate."""
    data.publish(
        [
            data.record(
                "a",
                kind="comment",
                parent=data.identity("missing-a", "comment"),
                root=data.identity("root"),
                unavailable=True,
            ),
            data.record(
                "b",
                kind="comment",
                parent=data.identity("missing-b", "comment"),
                root=data.identity("root"),
                unavailable=True,
            ),
            data.record(
                "other",
                kind="comment",
                parent=data.identity("missing-c", "comment"),
                root=data.identity("root-other"),
                unavailable=True,
            ),
            data.record(
                "a",
                target="two",
                kind="comment",
                parent=data.identity("missing-a", "comment", "two"),
                root=data.identity("root", "post", "two"),
                unavailable=True,
            ),
        ]
    )
    page = BrowseQueries(data.database).query(
        BrowseRequest(entity="discussion", view="thread", thread_id=1)
    )
    assert {value.record.id for value in page.records} == {1, 2}
    assert page.total_matches == 1 and page.notices
    assert all(value.boundary for value in page.records)


def test_oversized_record_has_bounded_preview_and_complete_inspection(data: BrowseFixture) -> None:
    """Large Unicode/HTML-like content stays available through explicit complete JSON."""
    content = '<strong title="é">&</strong>' * 10000
    data.publish([data.record("large", content=content)])
    service = BrowseQueries(data.database, data.entities)
    page = service.query(BrowseRequest(entity="discussion", view="chronological"))
    assert page.total_matches == 1
    assert len(ContentPreview.text(content)) <= 4000
    detail = service.detail("discussion", 1)
    preview = RecordInspection.preview(detail, 65536)
    assert preview.truncated and len(preview.text) <= 4000
    chunks = list(RecordInspection.chunks(detail))
    assert all(len(part) <= 16384 for part in chunks)
    complete = json.loads("".join(chunks))
    assert complete["record"]["payload"]["content"] == content
    assert "current_entity" not in complete["schema"]
    assert RecordInspection.preview(detail, 4_000_000).truncated is False
    assert detail.record.payload["content"] == content
    with pytest.raises(BrowseError):
        service.detail("discussion", 999)
    with pytest.raises(BrowseError):
        service.detail("other", 1)


def test_view_uses_one_snapshot_during_coordinated_publication(
    data: BrowseFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer committing between reader queries cannot mix page/header boundaries."""
    with sqlite3.connect(str(data.database.engine.url.database)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    data.publish([data.record("a"), data.record("b")])
    service = BrowseQueries(data.database)
    captured, release = Event(), Event()
    watermark = service.catalog.watermark

    def coordinated(session: Session, entity: str) -> int:
        """Pause only the original reader after establishing its real database snapshot."""
        result = watermark(session, entity)
        if not captured.is_set():
            captured.set()
            assert release.wait(10), "writer did not release reader"
        return result

    monkeypatch.setattr(service.catalog, "watermark", coordinated)
    request = BrowseRequest(entity="discussion", view="chronological", page_size=1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.view, request)
        try:
            assert captured.wait(10), "reader did not establish snapshot"
            data.now += timedelta(days=1)
            data.publish([data.record("a", posted=data.now), data.record("new")])
        finally:
            release.set()
        original = future.result(timeout=10)
    assert original.summary.records == original.page.total_matches == 2
    assert [value.record.id for value in original.page.records] == [2]
    fresh = service.view(request)
    assert fresh.summary.records == fresh.page.total_matches == 3
    assert fresh.summary.watermark == fresh.page.watermark > original.page.watermark
    assert [value.record.id for value in fresh.page.records] == [1]
    with pytest.raises(BrowseError) as failure:
        service.query(request.model_copy(update={"cursor": original.page.next_cursor}))
    assert failure.value.kind == "stale"


def test_browsing_does_not_write_collection_or_account_state(data: BrowseFixture) -> None:
    """Catalog, header, feed, thread and detail reads leave all durable data unchanged."""
    data.publish(
        [data.record("root"), data.record("child", kind="comment", parent=data.identity("root"))],
        empty_target="empty",
    )
    tables = [
        EntityRow,
        EntitySchemaRow,
        RecordRow,
        PublicationRow,
        RecordObservationRow,
        FeedTrackingRow,
        RevisionRow,
        UserRow,
        GrantRow,
    ]
    with data.database.read() as session:
        before = {
            table.__tablename__: [
                dict(row) for row in session.execute(select(table.__table__)).mappings()
            ]
            for table in tables
        }
    service = BrowseQueries(data.database, data.entities)
    service.view(BrowseRequest(entity="discussion"))
    service.view(BrowseRequest(entity="discussion", view="chronological"))
    service.query(BrowseRequest(entity="discussion", view="thread", thread_id=2, focus=2))
    service.detail("discussion", 1)
    with data.database.read() as session:
        after = {
            table.__tablename__: [
                dict(row) for row in session.execute(select(table.__table__)).mappings()
            ]
            for table in tables
        }
    assert after == before


def test_large_feed_has_bounded_materialization_and_batched_queries(
    data: BrowseFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Measure row/query bounds and actual SQLite plans without timing thresholds."""
    records = [data.record("root", posted=data.now)]
    records.extend(
        data.record(
            str(index),
            kind="comment",
            parent=data.identity("root"),
            posted=data.now + timedelta(seconds=index),
        )
        for index in range(1, 2400)
    )
    data.publish(records)
    data.publish([data.record("extra")])
    service = BrowseQueries(data.database)
    statements: list[str] = []
    batches: list[int] = []
    loaded: list[int] = []
    materialize = RecordMaterializer.records

    def track_rows(session: Session, rows: Sequence[RecordRow]) -> list[StoredRecord]:
        """Record actual payload materialization passed to detached record creation."""
        batches.append(len(rows))
        return materialize(session, rows)

    def track_sql(
        connection: Connection,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        """Count reads only, excluding transaction-control events."""
        del connection, context, cursor, executemany, parameters
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            statements.append(statement)

    def track_load(session: Session, value: object) -> None:
        """Count actual ORM payload rows, including pagination lookahead."""
        del session
        if isinstance(value, RecordRow):
            loaded.append(value.id)

    monkeypatch.setattr(RecordMaterializer, "records", track_rows)
    event.listen(data.database.engine, "before_cursor_execute", track_sql)
    event.listen(Session, "loaded_as_persistent", track_load)
    try:
        request = BrowseRequest(entity="discussion", view="chronological", page_size=50)
        page = service.query(request)
    finally:
        event.remove(data.database.engine, "before_cursor_execute", track_sql)
        event.remove(Session, "loaded_as_persistent", track_load)
    assert page.total_matches == 2401 and len(page.records) == 50
    assert batches == [50]
    assert len(loaded) == 51
    assert len(statements) <= 7
    assert sum("FROM publications" in statement for statement in statements) == 1
    assert sum("FROM entity_schemas" in statement for statement in statements) == 1
    statement = service.ordered(service.matches(request), request).limit(51)
    compiled = statement.compile(data.database.engine, compile_kwargs={"literal_binds": True})
    with data.database.read() as session:
        plan = session.connection().exec_driver_sql(f"EXPLAIN QUERY PLAN {compiled}").fetchall()
    description = "\n".join(str(row) for row in plan)
    assert "SEARCH records USING INDEX ix_record_entity_" in description
    assert "TEMP B-TREE" not in description
    (tmp_path / "browse-query-plan.txt").write_text(description)
    print(f"Browse query plan (2401 records, 50 matches, {len(statements)} reads):\n{description}")
    batches.clear()
    loaded.clear()
    event.listen(Session, "loaded_as_persistent", track_load)
    try:
        thread = service.query(
            BrowseRequest(entity="discussion", view="thread", thread_id=1, page_size=50)
        )
    finally:
        event.remove(Session, "loaded_as_persistent", track_load)
    assert thread.total_matches == 2399 and len(thread.records) == 51
    assert batches == [51] and len(loaded) <= 53
    batches.clear()
    classifier = ClassificationService(PresentationRegistry.builtins())
    catalog = BrowseCatalog(
        data.entities,
        lambda record, schema: classifier.classify(record, schema, data.entity.presentation),
    )
    with data.database.read() as session:
        boundary = catalog.watermark(session, "discussion")
        summary = catalog.summary(session, "discussion", None, boundary)
        assert summary.posts == 2 and summary.comments == 2399
        assert max(batches) <= 300 and sum(batches) == 2401
        batches.clear()
        catalog.summary(session, "discussion", None, boundary)
        assert batches == []
