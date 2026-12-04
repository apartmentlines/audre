"""Verify shared event history selection, encrypted continuation and scope-safe metadata."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import tracemalloc

import pytest
from sqlalchemy import delete

from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.reader import EventReader
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.stream import EventStream
from audre.domain.contracts import Event
from audre.domain.errors import ConfigurationError
from audre.domain.event_queries import EventBatch, EventQuery, LocalEventQuery
from audre.storage.database import Database
from audre.storage.tables import EventRow


class ReaderFixture:
    """Build synthetic histories and make continuation expectations explicit."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database
        self.writer: EventWriter = EventWriter(database, SecretRedactor())
        self.reader: EventReader = EventReader(database)

    def append(self, index: int, **fields: object) -> int:
        """Publish one configurable synthetic event and return its committed position."""
        event = Event.model_validate(
            {
                "occurred_at": datetime.now(UTC),
                "severity": "info",
                "operation": "step.started",
                "message": f"Event {index}",
                "entities": ["sample"],
            }
            | fields
        )
        identifier = self.writer.append(event)
        assert identifier is not None
        return identifier

    @staticmethod
    def ids(page: EventBatch) -> list[int]:
        """Extract stored IDs without using private cursor positions."""
        return [int(str(item["id"])) for item in page.events]


def test_default_tail_and_frozen_selection_resume_without_gaps(database: Database) -> None:
    """Latest-N freezes membership across pages while resume includes later commits."""
    fixture = ReaderFixture(database)
    for index in range(60):
        fixture.append(index)
    assert fixture.ids(fixture.reader.events(EventQuery())) == list(range(11, 61))
    first = fixture.reader.events(EventQuery(tail=7, page_size=3))
    assert fixture.ids(first) == [54, 55, 56]
    assert first.next_cursor and first.resume_cursor is None
    fixture.append(60)
    second = fixture.reader.events(EventQuery(cursor=first.next_cursor, page_size=2))
    third = fixture.reader.events(EventQuery(cursor=second.next_cursor, page_size=3))
    assert fixture.ids(second) + fixture.ids(third) == [57, 58, 59, 60]
    assert third.next_cursor is None and third.resume_cursor
    following = fixture.reader.events(EventQuery(resume=third.resume_cursor))
    assert fixture.ids(following) == [61]


def test_new_only_and_filtered_batches_advance_without_replay(database: Database) -> None:
    """Empty matching pages still advance beyond events a viewer deliberately excludes."""
    fixture = ReaderFixture(database)
    fixture.append(1, severity="error")
    start = fixture.reader.events(EventQuery(tail=0, severity="warning"))
    assert not start.events and start.resume_cursor
    fixture.append(2, severity="debug")
    empty = fixture.reader.events(EventQuery(resume=start.resume_cursor, severity="warning"))
    assert not empty.events and empty.resume_cursor
    error_id = fixture.append(3, severity="error")
    final = fixture.reader.events(EventQuery(resume=empty.resume_cursor, severity="warning"))
    assert fixture.ids(final) == [error_id]
    assert not fixture.reader.events(
        EventQuery(resume=final.resume_cursor, severity="warning")
    ).events


def test_filters_combine_dimensions_and_preserve_time_boundaries(database: Database) -> None:
    """Arrays OR together; identity, minimum severity and time predicates AND together."""
    fixture = ReaderFixture(database)
    now = datetime.now(UTC)
    common = {"plan": "collect", "step": "fetch", "site": "reddit", "occurred_at": now}
    selected = fixture.append(1, **common, severity="error", operation="step.completed")
    fixture.append(2, **common, severity="debug")
    fixture.append(3, **(common | {"plan": "other"}), severity="warning")
    fixture.append(4, **(common | {"occurred_at": now + timedelta(seconds=1)}), severity="error")
    query = EventQuery(
        plans=["collect"],
        steps=["fetch"],
        sites=["facebook", "reddit"],
        operations=["step.started", "step.completed"],
        severity="warning",
        since=now,
        until=now + timedelta(seconds=1),
    )
    assert fixture.ids(fixture.reader.events(query)) == [selected]


def test_cursor_rejects_principal_scope_filter_kind_and_generation_changes(
    database: Database,
) -> None:
    """Encrypted cursors neither expose positions nor grant access across identities."""
    fixture = ReaderFixture(database)
    for index in range(3):
        fixture.append(index)
    allowed = frozenset({"sample"})
    first = fixture.reader.events(
        EventQuery(page_size=1), allowed_entities=allowed, principal="alice:1"
    )
    assert first.next_cursor
    for query, scope, principal in (
        (EventQuery(cursor=first.next_cursor), allowed, "bob:1"),
        (EventQuery(cursor=first.next_cursor), frozenset(), "alice:1"),
        (EventQuery(cursor=first.next_cursor, severity="debug"), allowed, "alice:1"),
        (EventQuery(resume=first.next_cursor), allowed, "alice:1"),
        (EventQuery(cursor=first.next_cursor[:-4] + "AAAA"), allowed, "alice:1"),
    ):
        with pytest.raises(ConfigurationError, match="cursor"):
            fixture.reader.events(query, allowed_entities=scope, principal=principal)
    EventStream.rotate(database)
    with pytest.raises(ConfigurationError, match="cursor"):
        fixture.reader.events(
            EventQuery(cursor=first.next_cursor), allowed_entities=allowed, principal="alice:1"
        )


def test_mixed_event_filters_cannot_probe_hidden_context(database: Database) -> None:
    """Filtering a hidden plan/operation must not reveal whether its private value matches."""
    fixture = ReaderFixture(database)
    fixture.append(
        1,
        entities=["sample", "secret"],
        plan="private",
        operation="private.operation",
        details={"hidden": "content"},
        entity_details={"sample": {"count": 1}, "secret": {"hidden": "content"}},
    )
    allowed = frozenset({"sample"})
    page = fixture.reader.events(EventQuery(), allowed_entities=allowed, principal="alice")
    assert page.events[0]["operation"] == "event.scoped"
    assert page.events[0]["entity_details"] == {"sample": {"count": 1}}
    assert "private" not in page.model_dump_json() and "hidden" not in page.model_dump_json()
    for query in (EventQuery(plans=["private"]), EventQuery(operations=["private.operation"])):
        assert not fixture.reader.events(query, allowed_entities=allowed).events
    assert (
        len(
            fixture.reader.events(
                EventQuery(operations=["event.scoped"]), allowed_entities=allowed
            ).events
        )
        == 1
    )


def test_gap_notices_do_not_disclose_unauthorized_deletions(database: Database) -> None:
    """Retention notices derive only from deletion scope visible to this caller."""
    fixture = ReaderFixture(database)
    hidden = fixture.append(1, entities=["secret"])
    with database.transaction() as session:
        EventStream.record_deletions(session, [hidden])
        session.execute(delete(EventRow))
    allowed = frozenset({"sample"})
    assert not fixture.reader.events(EventQuery(tail="all"), allowed_entities=allowed).notices
    visible = fixture.append(2)
    with database.transaction() as session:
        EventStream.record_deletions(session, [visible])
        session.execute(delete(EventRow))
    page = fixture.reader.events(EventQuery(tail="all"), allowed_entities=allowed)
    assert not page.events and page.resume_cursor
    assert [notice.code for notice in page.notices] == ["retention_gap"]
    assert "secret" not in page.model_dump_json()
    next_id = fixture.append(3)
    assert fixture.ids(
        fixture.reader.events(EventQuery(resume=page.resume_cursor), allowed_entities=allowed)
    ) == [next_id]


def test_recording_notices_require_authorized_execution_evidence(database: Database) -> None:
    """A filtered-out lifecycle still exposes recording limitations only to its entities."""
    writer = EventWriter(database, SecretRedactor(), "error")
    audit = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = audit.start_run("default", "test", 1, "test", "owner", now)
    audit.start_attempt(run, "collect", ["sample"], now)
    reader = EventReader(database)
    query = EventQuery(run_id=run.id.value, severity="debug", tail="all")
    hidden = reader.events(query, allowed_entities=frozenset({"other"}))
    assert not hidden.events and not hidden.notices
    visible = reader.events(query, allowed_entities=frozenset({"sample"}))
    assert not visible.events and visible.notices[0].details["record_level"] == "error"


def test_numeric_start_is_validated_and_exclusive(database: Database) -> None:
    """Only local readers accept raw positions and cannot skip beyond committed history."""
    fixture = ReaderFixture(database)
    first = fixture.append(1)
    second = fixture.append(2)
    page = fixture.reader.events(LocalEventQuery(after_event_id=first))
    assert fixture.ids(page) == [second]
    with pytest.raises(ConfigurationError, match="boundary"):
        fixture.reader.events(LocalEventQuery(after_event_id=second + 1))


def test_large_history_is_read_in_bounded_memory(database: Database) -> None:
    """A history larger than the memory budget must drain as small pages, not one list."""
    fixture = ReaderFixture(database)
    event = Event(
        occurred_at=datetime.now(UTC),
        severity="info",
        operation="test.large",
        message="Metadata",
        details={"metadata": "x" * 8192},
    )
    with database.transaction() as session:
        for _ in range(1200):
            fixture.writer.write(session, event)
    tracemalloc.start()
    try:
        page = fixture.reader.events(EventQuery(tail="all", page_size=25))
        count = len(page.events)
        while page.next_cursor:
            page = fixture.reader.events(EventQuery(cursor=page.next_cursor, page_size=25))
            assert len(page.events) <= 25
            count += len(page.events)
        _, peak = tracemalloc.get_traced_memory()
        assert count == 1200 and page.resume_cursor is not None
        assert peak < 8_000_000
    finally:
        tracemalloc.stop()
