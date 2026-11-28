"""Verify query membership, complete ancestry and incremental diagnostic observations."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from audre.diagnostics.artifacts import ArtifactStore
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.queries import DiagnosticQueries
from audre.diagnostics.redaction import SecretRedactor
from audre.config.settings import DiagnosticsSettings
from audre.domain.contracts import (
    AttemptId,
    CollectedRecord,
    Entity,
    Event,
    IdentityDefinition,
    Outcome,
    RunId,
)
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.queries import DiagnosticQuery, RecordQuery
from audre.storage.database import Database
from audre.storage.publication import PublicationContext, Publisher
from audre.storage.queries import RecordQueries
from audre.storage.tables import EventRow, RecordRow


class QueryFixture:
    """Create real publications with controlled dates and nested identities."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.service = RecordQueries(database)
        self.entity = Entity(
            name="sample",
            display_name="Sample",
            identity=IdentityDefinition(fields=["id"]),
            payload_schema={"type": "object", "required": ["id", "content"]},
            field_descriptions={"content": "Complete source text"},
            tracking_policy="version",
        )
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def record(
        self, identity: str, parent: str | None = None, source_time: datetime | None = None
    ) -> CollectedRecord:
        """Create an observed item whose source time can be unknown or old."""
        return CollectedRecord(
            entity=self.entity.name,
            source_identity=json.dumps([identity]),
            source_parent_identity=json.dumps([parent]) if parent else None,
            target="example",
            retrieved_at=self.now,
            source_posted_at=source_time,
            schema_version=self.entity.schema_version,
            payload={"id": identity, "content": f"text {identity}"},
        )

    def publish(self, records: list[CollectedRecord], profile: str = "default") -> int:
        """Commit a controlled publication with real provenance and membership metadata."""
        context = PublicationContext(
            run_id=RunId(value=uuid4()),
            attempt_id=AttemptId(value=uuid4()),
            profile=profile,
            plan="collect",
        )
        return (
            Publisher(self.database)
            .publish(records, {self.entity.name: self.entity}, context, self.now)
            .publication_id
        )


@pytest.fixture
def query_data(database: Database) -> QueryFixture:
    """Provide one isolated real database for each query scenario."""
    return QueryFixture(database)


def test_late_discovery_source_dates_and_full_values(query_data: QueryFixture) -> None:
    """An old item discovered today is new by publication time; unknown source dates stay unknown."""
    old = query_data.record("old", source_time=query_data.now - timedelta(days=365))
    old.payload["nested"] = {"numbers": [1, 2], "nullable": None}
    query_data.publish([old, query_data.record("unknown")])
    page = query_data.service.query(RecordQuery(since=query_data.now))
    assert page.total_matches == 2
    assert page.records[0].record.payload == old.payload
    assert page.records[1].record.source_posted_at is None
    assert len(page.schemas) == 1 and page.schemas[0]["field_descriptions"] == {
        "content": "Complete source text"
    }
    source = query_data.service.query(RecordQuery(time_field="source_posted", since=query_data.now))
    assert source.records == []
    historic = query_data.service.query(
        RecordQuery(time_field="source_posted", until=query_data.now)
    )
    assert [value.record.payload["id"] for value in historic.records] == ["old"]


def test_equal_timestamps_and_concurrent_insert_never_skip(query_data: QueryFixture) -> None:
    """Keyset paging freezes membership; a same-time later publication belongs to the next sweep."""
    query_data.publish([query_data.record(str(index)) for index in range(4)])
    request = RecordQuery(since=query_data.now, page_size=2)
    first = query_data.service.query(request)
    assert first.next_cursor is not None
    query_data.publish([query_data.record("later")])
    second = query_data.service.query(request.model_copy(update={"cursor": first.next_cursor}))
    assert second.next_cursor is None and second.total_matches == 4
    assert {str(value.record.payload["id"]) for value in first.records + second.records} == {
        "0",
        "1",
        "2",
        "3",
    }
    assert second.next_after_publication is not None
    following = query_data.service.query(
        RecordQuery(after_publication=second.next_after_publication)
    )
    assert [value.record.payload["id"] for value in following.records] == ["later"]


def test_concurrent_content_changes_use_frozen_membership(query_data: QueryFixture) -> None:
    """Updates across a page boundary cannot remove old matches or hide changes behind the cursor."""
    query_data.publish([query_data.record("one"), query_data.record("two")])
    request = RecordQuery(
        time_field="content_changed",
        since=query_data.now,
        until=query_data.now + timedelta(days=1),
        page_size=1,
    )
    first = query_data.service.query(request)
    query_data.now += timedelta(days=2)
    changed = [query_data.record("one"), query_data.record("two")]
    for record in changed:
        record.payload["content"] = "updated"
    query_data.publish(changed)
    second = query_data.service.query(request.model_copy(update={"cursor": first.next_cursor}))
    assert second.total_matches == 2 and len(second.records) == 1
    item = second.records[0]
    assert item.record.payload["content"] == "updated"
    assert item.matched_observation is not None
    assert item.matched_observation.content_changed_at < item.record.content_changed_at
    following = query_data.service.query(
        RecordQuery(
            time_field="content_changed", after_publication=second.next_after_publication or 0
        )
    )
    assert following.total_matches == 2
    query_data.publish(changed)
    noop = query_data.service.query(
        RecordQuery(
            time_field="content_changed", after_publication=following.next_after_publication or 0
        )
    )
    assert not noop.records


def test_full_context_deduplication_and_multi_page_ancestors(query_data: QueryFixture) -> None:
    """Old ancestors are complete and repeat across pages without advancing match cursors."""
    query_data.publish([query_data.record("root"), query_data.record("parent", parent="root")])
    query_data.now += timedelta(days=1)
    query_data.publish(
        [query_data.record("a", parent="parent"), query_data.record("b", parent="parent")]
    )
    request = RecordQuery(since=query_data.now, mode="new_in_context", page_size=1)
    first = query_data.service.query(request)
    second = query_data.service.query(request.model_copy(update={"cursor": first.next_cursor}))
    for page in (first, second):
        assert len(page.records) == 3 and page.total_matches == 2
        assert [item.record.payload["id"] for item in page.records[:2]] == ["root", "parent"]
        assert [item.is_match for item in page.records] == [False, False, True]
        assert len(page.schemas) == 1
    combined = query_data.service.query(request.model_copy(update={"page_size": 2}))
    assert len(combined.records) == 4
    with pytest.raises(AudreError, match="Complete ancestor"):
        query_data.service.query(request.model_copy(update={"max_response_records": 2}))
    assert second.next_cursor is None


def test_sibling_order_ties_unknown_times_and_response_bound(query_data: QueryFixture) -> None:
    """Presentation is parent-first with deterministic source chronology and explicit size failures."""
    query_data.publish(
        [
            query_data.record("root"),
            query_data.record("unknown", parent="root"),
            query_data.record("dated-one", parent="root", source_time=query_data.now),
            query_data.record("dated-two", parent="root", source_time=query_data.now),
        ]
    )
    page = query_data.service.query(RecordQuery(mode="new_in_context"))
    assert [item.record.payload["id"] for item in page.records] == [
        "root",
        "dated-one",
        "dated-two",
        "unknown",
    ]
    with pytest.raises(AudreError, match="byte limit"):
        query_data.service.query(RecordQuery(max_response_bytes=1024))


def test_provenance_id_schema_and_scope_filters(query_data: QueryFixture) -> None:
    """Queries filter permanent observation provenance and include each relevant schema only once."""
    query_data.publish([query_data.record("one")], "first")
    query_data.entity.schema_version = "2"
    query_data.entity.field_descriptions = {"content": "Version two meaning"}
    query_data.publish([query_data.record("two")], "second")
    page = query_data.service.query(RecordQuery())
    assert len(page.schemas) == 2
    one = query_data.service.query(RecordQuery(profile="first", plan="collect"))
    assert one.total_matches == 1
    identity = one.records[0].record.id
    assert (
        query_data.service.query(RecordQuery(record_ids=[identity])).records[0].record.id
        == identity
    )
    assert not query_data.service.query(RecordQuery(), allowed_entities=frozenset()).records
    assert (
        query_data.service.query(
            RecordQuery(), allowed_entities=frozenset({"sample"})
        ).total_matches
        == 2
    )
    assert not query_data.service.query(RecordQuery(entities=["missing"])).schemas


def test_cursor_rejects_filter_scope_and_format_changes(query_data: QueryFixture) -> None:
    """Cursors are query-bound and cannot bypass current authorization."""
    query_data.publish([query_data.record("one"), query_data.record("two")])
    first = query_data.service.query(RecordQuery(page_size=1))
    with pytest.raises(ConfigurationError, match="match this query"):
        query_data.service.query(
            RecordQuery(page_size=1, profile="other", cursor=first.next_cursor)
        )
    with pytest.raises(ConfigurationError, match="permissions"):
        query_data.service.query(
            RecordQuery(page_size=1, cursor=first.next_cursor), allowed_entities=frozenset()
        )
    with pytest.raises(ConfigurationError, match="Invalid query cursor"):
        query_data.service.query(RecordQuery(cursor="not base64"))


def test_diagnostic_paging_filters_and_retained_warnings(
    database: Database, tmp_path: Path
) -> None:
    """Scoped warning/recovery events remain independently observable with retry/artifact metadata."""
    writer = EventWriter(database, SecretRedactor())
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("default", "test", 1, "test", "owner", now)
    attempt = lifecycle.start_attempt(run, "collect", ["sample"], now)
    warning = Event(
        occurred_at=now,
        severity="warning",
        operation="login",
        message="Login needed",
        run_id=run.id,
        attempt_id=attempt.id,
        profile="default",
        plan="collect",
        site="reddit",
        entities=["sample"],
        category=ErrorCategory.AUTHENTICATION,
        outcome=Outcome.AWAITING_LOGIN,
    )
    lifecycle.transition(warning)
    lifecycle.transition(
        warning.model_copy(
            update={
                "severity": "info",
                "category": None,
                "outcome": Outcome.RUNNING,
                "operation": "recovered",
                "message": "Recovered",
            }
        )
    )
    service = DiagnosticQueries(database, tmp_path)
    request = DiagnosticQuery(run_id=run.id.value, page_size=1)
    first = service.events(request)
    seen = [event["id"] for event in first.events]
    page = first
    while page.next_cursor:
        page = service.events(request.model_copy(update={"cursor": page.next_cursor}))
        seen.extend(event["id"] for event in page.events)
    assert len(seen) == 4 and len(set(seen)) == 4
    warnings = service.events(
        DiagnosticQuery(entities=["sample"], severity="warning", site="reddit", since=now)
    )
    assert len(warnings.events) == 1
    summary = service.status(DiagnosticQuery(run_id=run.id.value))[0]
    assert summary["warning_count"] == 1 and summary["error_count"] == 0
    assert service.status(DiagnosticQuery(run_id=run.id.value, outcome="awaiting_login")) == []
    assert len(service.status(DiagnosticQuery(run_id=run.id.value, outcome="running"))) == 1
    store = ArtifactStore(tmp_path, database, DiagnosticsSettings(snapshots=True), SecretRedactor())
    evidence = store.write_text("snapshot", "sanitized content", now)
    writer.append(warning.model_copy(update={"artifacts": [evidence]}))
    following = service.events(DiagnosticQuery(after_event_id=page.next_after_event_id))
    assert following.events[0]["artifacts"] == [
        {"id": str(evidence.id), "kind": "snapshot", "availability": "available", "active": False}
    ]


def test_diagnostic_scope_precedes_mixed_details_and_counts(database: Database) -> None:
    """Unscoped events stay local; unauthorized entities never enter remote event details."""
    writer = EventWriter(database, SecretRedactor())
    now = datetime.now(UTC)
    writer.append(Event(occurred_at=now, severity="info", operation="local", message="local only"))
    writer.append(
        Event(
            occurred_at=now,
            severity="error",
            operation="mixed",
            message="private second entity",
            entities=["first", "second"],
            details={"private": "hidden"},
            entity_details={"first": {"count": 1}, "second": {"private": "hidden"}},
        )
    )
    result = DiagnosticQueries(database).events(
        DiagnosticQuery(), allowed_entities=frozenset({"first"})
    )
    assert len(result.events) == 1
    assert result.events[0]["entities"] == ["first"]
    assert result.events[0]["entity_details"] == {"first": {"count": 1}}
    assert (
        "hidden" not in result.model_dump_json()
        and "private second" not in result.model_dump_json()
    )
    assert (
        not DiagnosticQueries(database)
        .events(DiagnosticQuery(), allowed_entities=frozenset())
        .events
    )


def test_read_session_is_a_real_sqlite_snapshot(database: Database) -> None:
    """SELECT-based pages retain one database transaction until the read scope exits."""
    with database.read() as session:
        session.scalar(select(RecordRow.id).limit(1))
        raw = session.connection().connection.driver_connection
        assert isinstance(raw, sqlite3.Connection) and raw.in_transaction


def test_event_cursor_survives_retention_without_rewinding(database: Database) -> None:
    """Deleted audit rows shorten a page; the continuation boundary remains valid."""
    writer = EventWriter(database, SecretRedactor())
    for index in range(3):
        writer.append(
            Event(
                occurred_at=datetime.now(UTC), severity="info", operation="test", message=str(index)
            )
        )
    service = DiagnosticQueries(database)
    request = DiagnosticQuery(page_size=1)
    first = service.events(request)
    with database.transaction() as session:
        session.execute(delete(EventRow))
    rest = service.events(request.model_copy(update={"cursor": first.next_cursor}))
    assert rest.events == [] and rest.next_after_event_id == first.snapshot_event_id
    writer.append(
        Event(occurred_at=datetime.now(UTC), severity="info", operation="new", message="later")
    )
    following = service.events(DiagnosticQuery(after_event_id=rest.next_after_event_id))
    assert len(following.events) == 1
