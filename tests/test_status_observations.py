"""Exercise target attribution and bounded run/attempt continuations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.reader import EventReader
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.status import StatusObservations
from audre.domain.contracts import Event
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.event_queries import EventQuery, StatusPageQuery
from audre.domain.target_queries import TargetIdentity
from audre.storage.database import Database
from audre.storage.tables import PublicationRow
from .test_retrieval_tracking import TrackingFixture


def test_target_diagnostics_aliases_and_mixed_scope(database: Database) -> None:
    """Structured target evidence matches aliases; unassigned and hidden shared data do not."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection(empty=True))
    writer = EventWriter(database, SecretRedactor())
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("default", "test", 1, "test", "owner", now)
    selected = lifecycle.start_attempt(
        run, "collect", ["discussion"], now, target=fixture.scope.target.rstrip("/")
    )
    lifecycle.start_attempt(run, "collect", ["discussion"], now, target="different")
    lifecycle.start_attempt(run, "collect", ["discussion"], now)
    lifecycle.start_attempt(
        run, "collect", ["discussion", "hidden"], now, target=fixture.scope.target
    )
    writer.emit(
        Event(
            occurred_at=now,
            severity="info",
            operation="historical",
            message=fixture.scope.target,
            entities=["discussion"],
        )
    )
    writer.emit(
        Event(
            occurred_at=now,
            severity="info",
            operation="scoped",
            message="shared private message",
            entities=["discussion", "hidden"],
            entity_details={"discussion": {"target": fixture.scope.target}},
        )
    )
    identities = [TargetIdentity(entity="discussion", target=fixture.scope.target)]
    allowed = frozenset({"discussion"})
    events = EventReader(database).events(
        EventQuery(targets=identities, tail="all"), allowed_entities=allowed
    )
    assert len(events.events) == 2
    assert events.events[0]["attempt_id"] == str(selected.id.value)
    assert events.events[1]["operation"] == "event.scoped"
    assert "shared private message" not in str(events)
    assert any(notice.code == "target_attribution" for notice in events.notices)
    status = StatusObservations(database).query(
        StatusPageQuery(targets=identities), allowed_entities=allowed
    )
    assert len(status.runs) == 1 and status.runs[0]["attempt_count"] == 1
    with pytest.raises(ConfigurationError, match="access denied"):
        EventReader(database).events(
            EventQuery(targets=[TargetIdentity(entity="hidden", target="x")]),
            allowed_entities=allowed,
        )


def test_status_pages_attempts_concurrency_and_cursor_scopes(database: Database) -> None:
    """Both levels drain completely; later starts and changed cursor scopes cannot enter the sweep."""
    writer = EventWriter(database, SecretRedactor(), "error")
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC) - timedelta(days=1)
    run_ids = set()
    attempt_ids = set()
    for index in range(3):
        run = lifecycle.start_run(
            "default", "test", 1, "test", "owner", now + timedelta(hours=index)
        )
        run_ids.add(str(run.id.value))
        for count in range(5):
            attempt = lifecycle.start_attempt(
                run, "collect", ["visible"], now + timedelta(hours=index, minutes=count)
            )
            attempt_ids.add(str(attempt.id.value))
    reader = StatusObservations(database)
    allowed = frozenset({"visible"})
    query = StatusPageQuery(page_size=1, attempt_page_size=2)
    first = reader.query(query, allowed_entities=allowed, principal="alice")
    assert first.next_cursor is not None
    later = datetime.now(UTC) + timedelta(seconds=1)
    new_run = lifecycle.start_run("default", "test", 1, "test", "owner", later)
    lifecycle.start_attempt(new_run, "collect", ["visible"], later)
    found_runs = set()
    found_attempts = set()
    page = first
    while True:
        row = page.runs[0]
        found_runs.add(str(row["id"]))
        assert row["attempt_count"] == 5
        while True:
            attempts = row["attempts"]
            assert isinstance(attempts, list) and len(attempts) <= 2
            found_attempts.update(str(item["id"]) for item in attempts if isinstance(item, dict))
            token = row["next_attempt_cursor"]
            if token is None:
                break
            row = reader.query(
                query.model_copy(update={"attempt_cursor": token}),
                allowed_entities=allowed,
                principal="alice",
            ).runs[0]
        if page.next_cursor is None:
            break
        page = reader.query(
            query.model_copy(update={"cursor": page.next_cursor}),
            allowed_entities=allowed,
            principal="alice",
        )
    assert found_runs == run_ids and found_attempts == attempt_ids
    for controls in (
        {"attempt_cursor": first.next_cursor},
        {"cursor": first.runs[0]["next_attempt_cursor"]},
    ):
        with pytest.raises(ConfigurationError, match="query"):
            reader.query(
                query.model_copy(update=controls), allowed_entities=allowed, principal="alice"
            )
    for grants, principal in ((allowed, "bob"), (frozenset({"visible", "other"}), "alice")):
        with pytest.raises(ConfigurationError, match="permissions"):
            reader.query(
                query.model_copy(update={"cursor": first.next_cursor}),
                allowed_entities=grants,
                principal=principal,
            )
    with pytest.raises(ConfigurationError, match="query"):
        reader.query(
            query.model_copy(update={"cursor": first.next_cursor, "profiles": ["changed"]}),
            allowed_entities=allowed,
            principal="alice",
        )


def test_status_publication_lists_and_event_responses_are_bounded(database: Database) -> None:
    """Large parent attempts retain accurate SQL totals without unbounded publication IDs."""
    writer = EventWriter(database, SecretRedactor())
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("default", "test", 1, "test", "owner", now)
    parent = lifecycle.start_attempt(run, "collect", ["visible"], now)
    with database.transaction() as session:
        session.add_all(
            [
                PublicationRow(
                    run_id=str(run.id.value),
                    attempt_id=str(uuid4()),
                    parent_attempt_id=str(parent.id.value),
                    profile="default",
                    plan="collect",
                    published_at=now,
                    inserted=1,
                )
                for _ in range(205)
            ]
        )
    result = StatusObservations(database).query(
        StatusPageQuery(), allowed_entities=frozenset({"visible"})
    )
    attempts = result.runs[0]["attempts"]
    assert isinstance(attempts, list) and isinstance(attempts[0], dict)
    attempt = attempts[0]
    assert attempt["publication_counts"] == {
        "publications": 205,
        "inserted": 205,
        "updated": 0,
        "unchanged": 0,
        "skipped": 0,
    }
    assert isinstance(attempt["publication_ids"], list) and len(attempt["publication_ids"]) == 200
    assert attempt["publication_ids_truncated"] is True
    with pytest.raises(AudreError, match="byte limit"):
        StatusObservations(database).query(StatusPageQuery(max_response_bytes=1024))
    writer.emit(
        Event(
            occurred_at=now,
            severity="info",
            operation="large",
            message="x" * 4000,
            entities=["visible"],
        )
    )
    with pytest.raises(AudreError, match="byte limit"):
        EventReader(database).events(EventQuery(operations=["large"], max_response_bytes=1024))
