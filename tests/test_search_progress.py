"""Verify sync heartbeats, committed counts, bounded waits and foreground output."""

from __future__ import annotations

from collections.abc import Callable

import io
import json
import logging
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from audre.cli.options import InvocationOptions
from audre.cli.shell import AudreShell
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.diagnostics.logging import EventLogHandler, EventLogging
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Event
from audre.search.backend import SearchUnavailable
from audre.search.progress import SearchProgress
from audre.storage.database import Database
from audre.storage.tables import EventRow, SearchIndexRow, SearchRecordRow
from .test_search import SearchFixture


class ProgressClock:
    """Capture events and advance polling time without wall-clock sleeps."""

    def __init__(self) -> None:
        self.time: float = 0.0
        self.events: list[Event] = []

    def clock(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.time += seconds

    def emit(self, event: Event) -> None:
        self.events.append(event)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Keep the operation deadline and progress clock on the same timeline."""
        monkeypatch.setattr("audre.search.writer.monotonic", self.clock)
        monkeypatch.setattr("audre.search.writer.sleep", self.sleep)

        def timed_progress(notify: Callable[[Event], None] | None) -> SearchProgress:
            """Keep progress reporting on the controlled polling clock."""
            return SearchProgress(notify, clock=self.clock)

        monkeypatch.setattr(
            "audre.search.writer.SearchProgress",
            timed_progress,
        )


def test_progress_throttles_counts_but_reports_waits_and_phase_changes() -> None:
    clock = ProgressClock()
    displayed: list[Event] = []
    progress = SearchProgress(displayed.append, clock=clock.clock)
    with EventLogging.bind(clock):
        progress.report("indexing records")
        for count in range(1, 50):
            clock.time = count / 10
            progress.indexed = count
            progress.report()
        assert len(clock.events) == 1
        clock.time = 5
        progress.report()
        progress.task_id, progress.task_status = 42, "processing"
        clock.time = 10
        progress.report()
        progress.report("complete")
    assert displayed == clock.events
    assert [event.details["elapsed_seconds"] for event in clock.events] == [0, 5, 10, 10]
    assert "task 42 processing" in clock.events[2].message
    assert clock.events[-1].details["indexed"] == 49


def test_slow_sync_reports_unconfirmed_task_then_success(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    clock = ProgressClock()
    clock.install(monkeypatch)

    def task(uid: int) -> SimpleNamespace:
        del uid
        status = "enqueued" if clock.time < 6 else "processing" if clock.time < 12 else "succeeded"
        return SimpleNamespace(status=status, enqueued_at=fixture.stamp)

    fixture.client.get_task.side_effect = task
    with EventLogging.bind(clock):
        result = fixture.writer.sync()
    assert result["indexed"] == 1
    waiting = [event for event in clock.events if event.details["task_id"] is not None]
    assert [event.details["task_status"] for event in waiting] == ["enqueued", "processing"]
    assert all(event.details["indexed"] == 0 for event in waiting)
    final = clock.events[-1]
    assert final.details["phase"] == "complete"
    assert final.details["indexed"] == final.details["checked"] == 1
    assert final.details["task_id"] is None
    assert fixture.writer.progress is None


@pytest.mark.parametrize("outcome", ["deadline", "failed", "interrupted"])
def test_unfinished_sync_preserves_counts_and_cleans_up_progress(
    database: Database, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    clock = ProgressClock()
    clock.install(monkeypatch)
    fixture.status = "processing"
    if outcome == "failed":
        fixture.status = "failed"
    elif outcome == "interrupted":
        fixture.client.get_task.side_effect = KeyboardInterrupt
    error = KeyboardInterrupt if outcome == "interrupted" else SearchUnavailable
    with EventLogging.bind(clock), pytest.raises(error):
        fixture.writer.sync(seconds=6)
    assert clock.events[-1].details["phase"] == "stopped"
    assert all(event.details["indexed"] == 0 for event in clock.events)
    assert fixture.writer.progress is None
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.confirmed is None
        index = session.get(SearchIndexRow, 1)
        assert index is not None
        assert (index.task_id is not None) == (outcome != "failed")


def test_reconciliation_counts_unchanged_oversized_and_deleted(database: Database) -> None:
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("unchanged")])
    fixture.writer.sync()
    fixture.documents["orphan"] = {"id": "orphan", "fingerprint": "old"}
    fixture.publication.publish([fixture.publication.record("oversized")])
    fixture.payload_limit = 1
    clock = ProgressClock()
    with EventLogging.bind(clock):
        result = fixture.writer.sync()
    details = clock.events[-1].details
    assert details["phase"] == "incomplete"
    assert details["checked"] == details["remote_scanned"] == 2
    assert details["indexed"] == result["indexed"] == 0
    assert details["failed"] == result["failed"] == 1
    assert details["deleted"] == result["deleted"] == 1


def test_automatic_indexing_waits_for_slow_tasks_without_a_deadline(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slow healthy tasks are confirmed without a deadline warning or excessive polling."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    clock = ProgressClock()
    clock.install(monkeypatch)

    def task(uid: int) -> SimpleNamespace:
        del uid
        return SimpleNamespace(
            status="processing" if clock.time < 14 else "succeeded",
            enqueued_at=fixture.stamp,
        )

    fixture.client.get_task.side_effect = task
    monkeypatch.setattr(
        logging.getLogger("audre"),
        "handlers",
        [EventLogHandler(SecretRedactor(), logging.NullHandler(), debug=False)],
    )
    with EventLogging.bind(clock):
        fixture.writer.after_publication()
    assert clock.time >= 14
    assert fixture.client.get_task.call_count < 30
    assert not any(event.severity == "warning" for event in clock.events)
    assert not any(event.operation == "search.sync.progress" for event in clock.events)
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.confirmed == state.desired


def test_closed_progress_output_does_not_abort_sync(database: Database) -> None:
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    output = io.StringIO()
    output.close()
    clock = ProgressClock()

    def notify(event: Event) -> None:
        output.write(event.message)

    with EventLogging.bind(clock):
        assert fixture.writer.sync(notify=notify)["indexed"] == 1
    assert clock.events[-1].details["phase"] == "complete"


@pytest.mark.parametrize("machine", [False, True])
def test_foreground_progress_is_immediate_and_recorded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], machine: bool
) -> None:
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    try:
        fixture = SearchFixture(database)
        fixture.publication.publish([fixture.publication.record("one")])

        def selected_search_fixture(*args: object) -> SearchFixture:
            """Use the isolated search fixture for foreground commands."""
            del args
            return fixture

        monkeypatch.setattr("audre.cli.shell.SearchService", selected_search_fixture)
        output = io.StringIO()
        shell = AudreShell(InvocationOptions(machine=machine), stdout=output)
        observed: list[str] = []

        def task(uid: int) -> SimpleNamespace:
            del uid
            observed.append(capsys.readouterr().err if machine else output.getvalue())
            return SimpleNamespace(status="succeeded", enqueued_at=fixture.stamp)

        fixture.client.get_task.side_effect = task
        shell.onecmd_plus_hooks("search sync")
        assert shell.command_status == 0
        assert "Search sync: preparing" in observed[0]
        if machine:
            assert json.loads(output.getvalue())["data"]["indexed"] == 1
            assert "Search sync: complete" in capsys.readouterr().err
        else:
            assert "Search sync: complete" in output.getvalue()
        with database.read() as session:
            events = list(
                session.scalars(
                    select(EventRow)
                    .where(EventRow.operation == "search.sync.progress")
                    .order_by(EventRow.id)
                )
            )
            assert events[0].details["phase"] == "preparing"
            assert events[-1].details["phase"] == "complete"
    finally:
        database.close()
