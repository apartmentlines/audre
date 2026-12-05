"""Exercise committed stream positions, rollback, concurrency and scoped deletion gaps."""

from __future__ import annotations

from collections.abc import Generator


from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
import subprocess
import sys
from threading import Event as Signal

import pytest
from sqlalchemy import URL, delete, select
from sqlalchemy.exc import IntegrityError

from audre.diagnostics.events import EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.stream import EventStream
from audre.domain.contracts import Event
from audre.storage.database import Database
from audre.storage.tables import EventGapRow, EventRow


class StreamFixture:
    """Provide independent writers and snapshots for actual SQLite transactions."""

    @staticmethod
    def event(message: str = "test", entities: list[str] | None = None) -> Event:
        """Create a safe event with optional entity scope."""
        return Event(
            occurred_at=datetime.now(UTC),
            severity="info",
            operation="test",
            message=message,
            entities=entities or [],
        )

    @staticmethod
    def position(database: Database) -> int:
        """Read a committed boundary using a fresh snapshot."""
        with database.read() as session:
            return EventStream.state(session).high_water


def test_boundary_is_atomic_with_commit_rollback_and_savepoints(database: Database) -> None:
    """Only committed events advance the durable high-water position."""
    writer = EventWriter(database, SecretRedactor())
    with pytest.raises(RuntimeError), database.transaction() as session:
        writer.write(session, StreamFixture.event("rolled back"))
        assert EventStream.state(session).high_water == 1
        raise RuntimeError("abort outer transaction")
    assert StreamFixture.position(database) == 0
    with database.transaction() as session:
        first = writer.write(session, StreamFixture.event("first"))
        with pytest.raises(RuntimeError), session.begin_nested():
            writer.write(session, StreamFixture.event("savepoint rollback"))
            raise RuntimeError("abort savepoint")
        assert EventStream.state(session).high_water == first
        final = writer.write(session, StreamFixture.event("last"))
    assert StreamFixture.position(database) == final
    with database.read() as session:
        assert list(session.scalars(select(EventRow.message).order_by(EventRow.id))) == [
            "first",
            "last",
        ]


def test_retention_never_rewinds_position_or_reuses_committed_ids(database: Database) -> None:
    """Empty retained history keeps its boundary and rejects explicit ID reuse."""
    writer = EventWriter(database, SecretRedactor())
    first = writer.append(StreamFixture.event())
    assert first is not None
    with database.transaction() as session:
        session.execute(delete(EventRow))
    assert StreamFixture.position(database) == first
    second = writer.append(StreamFixture.event())
    assert second is not None and second > first
    with (
        pytest.raises(IntegrityError, match="position cannot be reused"),
        database.transaction() as session,
    ):
        row = EventRow(
            id=first,
            occurred_at=datetime.now(UTC),
            severity="info",
            operation="reuse",
            message="reused",
            details={},
        )
        session.add(row)
        session.flush()


def test_writer_order_is_commit_order(database: Database, database_path: Path) -> None:
    """A second engine cannot publish a higher position ahead of an unfinished writer."""
    entered, release = Signal(), Signal()

    def first_writer() -> None:
        with database.transaction() as session:
            EventWriter(database, SecretRedactor()).write(session, StreamFixture.event("first"))
            entered.set()
            assert release.wait(5)

    def second_writer() -> int:
        other = Database(URL.create("sqlite", database=str(database_path)))
        try:
            identifier = EventWriter(other, SecretRedactor()).append(StreamFixture.event("second"))
            assert identifier is not None
            return identifier
        finally:
            other.close()

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(first_writer)
        assert entered.wait(5)
        second = workers.submit(second_writer)
        try:
            assert StreamFixture.position(database) == 0
            assert not second.done()
        finally:
            release.set()
        first.result(timeout=5)
        assert second.result(timeout=5) == 2
    with database.read() as session:
        assert list(session.scalars(select(EventRow.message).order_by(EventRow.id))) == [
            "first",
            "second",
        ]


def test_event_writer_commits_while_reader_keeps_snapshot(
    database: Database, database_path: Path
) -> None:
    """Reading a stable snapshot must not block another profile's diagnostic commit."""
    writer = EventWriter(database, SecretRedactor())
    assert writer.append(StreamFixture.event("first")) == 1
    other = Database(URL.create("sqlite", database=str(database_path)))
    try:
        with ThreadPoolExecutor(max_workers=1) as workers:
            with database.read() as session:
                assert list(session.scalars(select(EventRow.message))) == ["first"]
                pending = workers.submit(
                    EventWriter(other, SecretRedactor()).append, StreamFixture.event("second")
                )
                assert pending.result(timeout=3) == 2
                assert list(session.scalars(select(EventRow.message))) == ["first"]
        assert StreamFixture.position(database) == 2
    finally:
        other.close()


def test_event_writer_waits_for_slow_transaction(database: Database, database_path: Path) -> None:
    """A long publication must not abort another run's diagnostic events."""
    entered, release, waiting, completed = Signal(), Signal(), Signal(), Signal()

    def slow_writer() -> None:
        with database.transaction() as session:
            EventWriter(database, SecretRedactor()).write(session, StreamFixture.event("first"))
            entered.set()
            assert release.wait(45)

    def event_writer() -> int | None:
        other = Database(URL.create("sqlite", database=str(database_path)))
        try:
            waiting.set()
            return EventWriter(other, SecretRedactor()).append(StreamFixture.event("second"))
        finally:
            other.close()
            completed.set()

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(slow_writer)
        assert entered.wait(5)
        second = workers.submit(event_writer)
        try:
            assert waiting.wait(5)
            assert not completed.wait(31)
        finally:
            release.set()
        first.result(timeout=5)
        assert second.result(timeout=5) == 2
    with database.read() as session:
        assert list(session.scalars(select(EventRow.message).order_by(EventRow.id))) == [
            "first",
            "second",
        ]


def test_retention_intervals_preserve_scope_and_merge_adjacent_deletions(
    database: Database,
) -> None:
    """Gap metadata covers only removed IDs and retains minimal authorization scope."""
    writer = EventWriter(database, SecretRedactor())
    for entities in (["one"], ["one"], ["two"], ["one", "two"], []):
        writer.append(StreamFixture.event(entities=entities))
    with database.transaction() as session:
        EventStream.record_deletions(session, [1, 2, 3, 4, 5])
        session.execute(delete(EventRow))
    with database.read() as session:
        gaps = list(session.scalars(select(EventGapRow).order_by(EventGapRow.first_id)))
        assert [(gap.first_id, gap.last_id, gap.entities) for gap in gaps] == [
            (1, 2, ["one"]),
            (3, 3, ["two"]),
            (4, 4, ["one", "two"]),
            (5, 5, []),
        ]
        assert EventStream.state(session).high_water == 5


def test_observer_brackets_only_outer_transaction_and_sees_committed_state(
    database: Database,
) -> None:
    """Registration precedes writes; completion follows the outer transaction outcome."""
    seen: list[tuple[str, int]] = []

    @contextmanager
    def observe() -> Generator[None]:
        seen.append(("begin", StreamFixture.position(database)))
        try:
            yield
        except BaseException:
            seen.append(("rollback", StreamFixture.position(database)))
            raise
        else:
            seen.append(("commit", StreamFixture.position(database)))

    database.observe_transaction = observe
    writer = EventWriter(database, SecretRedactor())
    with database.transaction() as session:
        with session.begin_nested():
            writer.write(session, StreamFixture.event())
    with pytest.raises(RuntimeError), database.transaction() as session:
        writer.write(session, StreamFixture.event())
        raise RuntimeError("abort")
    assert seen == [("begin", 0), ("commit", 1), ("begin", 1), ("rollback", 1)]


def test_generation_rotation_preserves_history_and_changes_cursor_secret(
    database: Database,
) -> None:
    """Restore rotation invalidates tokens without resetting committed positions."""
    EventWriter(database, SecretRedactor()).append(StreamFixture.event())
    with database.read() as session:
        state = EventStream.state(session)
        old_generation, old_key = state.generation, state.cursor_key
    generation = EventStream.rotate(database)
    with database.read() as session:
        state = EventStream.state(session)
        assert state.generation == generation != old_generation
        assert state.cursor_key != old_key
        assert state.high_water == 1


def test_independent_processes_commit_unique_ordered_events(
    database: Database, database_path: Path
) -> None:
    """Separate interpreter connections serialize into one complete durable stream."""
    command = [
        sys.executable,
        str(Path(__file__).parent / "workers" / "event_worker.py"),
        "--database",
        str(database_path),
    ]
    workers = [
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(3)
    ]
    try:
        for worker in workers:
            output, errors = worker.communicate(timeout=15)
            assert worker.returncode == 0, (output, errors)
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.communicate()
    with database.read() as session:
        assert list(session.scalars(select(EventRow.id).order_by(EventRow.id))) == list(
            range(1, 13)
        )
        assert EventStream.state(session).high_water == 12
