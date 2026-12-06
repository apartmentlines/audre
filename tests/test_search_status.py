"""Verify search coverage counts without per-record queries or document reconstruction."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.engine import Connection, ExecutionContext

from audre.config.credentials import Credentials
from audre.config.paths import PathResolver
from audre.search.projection import SearchProjection
from audre.search.service import SearchService
from audre.storage.database import Database
from audre.storage.tables import SearchIndexRow, SearchRecordRow
from .test_publication import PublicationFixture
from .test_retrieval_tracking import NOW, TrackingFixture


def test_status_empty_database(database: Database) -> None:
    """An empty installation has zero coverage and no deletion or failure work."""
    result = SearchService(PathResolver().resolve(), database, Credentials({})).status()
    assert result["local_confirmations"] == dict.fromkeys(
        ("current", "indexed", "missing", "stale", "pending", "failed"), 0
    )
    assert result["pending_deletions"] == 0
    assert result["failure_examples"] == []


@pytest.mark.parametrize("task_id", [None, 7])
def test_status_categories_and_pending_precedence(database: Database, task_id: int | None) -> None:
    """Count current records once and keep deletion failures outside current coverage."""
    publication = PublicationFixture(database)
    publication.publish([publication.record(str(i)) for i in range(8)])
    with database.transaction() as session:
        states = list(session.scalars(select(SearchRecordRow).order_by(SearchRecordRow.record_id)))
        session.delete(states[0])
        states[2].confirmed = states[2].desired
        states[3].confirmed = "outdated"
        states[4].failure = "pending failure"
        states[5].failure = "failed record"
        states[7].confirmed = states[7].desired
        states[7].failure = ""
        index = session.get(SearchIndexRow, 1)
        assert index is not None
        index.task_id = task_id
        index.submitted = {str(states[i].record_id): states[i].desired for i in (0, 4, 6)}
        index.submitted["10000"] = None
        session.add(
            SearchRecordRow(
                record_id=10000,
                entity="sample",
                desired=None,
                confirmed="deleted",
                projection_version=SearchProjection.VERSION,
                failure="deletion failure",
            )
        )
    result = SearchService(PathResolver().resolve(), database, Credentials({})).status()
    assert result["local_confirmations"] == {
        "current": 8,
        "indexed": 2,
        "missing": 3 if task_id is None else 1,
        "stale": 1,
        "pending": 0 if task_id is None else 3,
        "failed": 2 if task_id is None else 1,
    }
    assert result["pending_deletions"] == 1
    assert result["failure_examples"] == [
        {"record_id": states[4].record_id, "reason": "pending failure"},
        {"record_id": states[5].record_id, "reason": "failed record"},
        {"record_id": states[7].record_id, "reason": ""},
        {"record_id": 10000, "reason": "deletion failure"},
    ]


def test_status_detects_publication_and_projection_changes(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Content, target metadata and projection upgrades invalidate local confirmations."""
    publication = PublicationFixture(database)
    publication.publish([publication.record("one"), publication.record("two")])
    tracking = TrackingFixture(database)
    tracking.publish(tracking.collection())
    with database.transaction() as session:
        session.execute(update(SearchRecordRow).values(confirmed=SearchRecordRow.desired))
    service = SearchService(PathResolver().resolve(), database, Credentials({}))
    assert service.status()["local_confirmations"] == {
        "current": 4,
        "indexed": 4,
        "missing": 0,
        "stale": 0,
        "pending": 0,
        "failed": 0,
    }
    publication.publish([publication.record("one", {"content": "changed"})])
    metadata = tracking.collection(run_start=NOW + timedelta(hours=1), empty=True)
    metadata.completion.metadata.description = "Changed description"
    tracking.publish(metadata)
    assert service.status()["local_confirmations"] == {
        "current": 4,
        "indexed": 1,
        "missing": 0,
        "stale": 3,
        "pending": 0,
        "failed": 0,
    }
    monkeypatch.setattr(SearchProjection, "VERSION", SearchProjection.VERSION + 1)
    assert service.status()["local_confirmations"] == {
        "current": 4,
        "indexed": 0,
        "missing": 0,
        "stale": 4,
        "pending": 0,
        "failed": 0,
    }


def test_status_query_cost_does_not_grow_per_record(database: Database) -> None:
    """Coverage reads a fixed number of queries without loading collected payloads."""
    publication = PublicationFixture(database)
    publication.publish([publication.record(str(i)) for i in range(501)])
    statements: list[str] = []

    def capture(
        connection: Connection,
        cursor: object,
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        """Record SELECT statements only during the status operation."""
        del connection, cursor, parameters, context, executemany
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(database.engine, "before_cursor_execute", capture)
    try:
        result = SearchService(PathResolver().resolve(), database, Credentials({})).status()
    finally:
        event.remove(database.engine, "before_cursor_execute", capture)
    assert result["local_confirmations"] == {
        "current": 501,
        "indexed": 0,
        "missing": 501,
        "stale": 0,
        "pending": 0,
        "failed": 0,
    }
    assert len(statements) <= 5
    assert all("records.payload" not in statement for statement in statements)
