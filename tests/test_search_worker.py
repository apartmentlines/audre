"""Exercise background indexing lifecycle and durable recovery with real database sessions."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from meilisearch import Client
from meilisearch.errors import MeilisearchCommunicationError
from sqlalchemy import select

from audre.diagnostics.logging import EventLogHandler
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import JsonObject, Outcome, ProfileRun
from audre.plans.preflight import PreparedProfile
from audre.plans.runner import AttemptResult, RunControl
from audre.search.worker import SearchWorker
from audre.storage.database import Database
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.tables import EventRow, SearchIndexRow, SearchRecordRow
from .test_runner import RunnerFixture
from .test_search import SearchFixture


def test_publications_during_indexing_are_coalesced_and_drained(database: Database) -> None:
    """Collection can commit newer versions while the worker waits on an older submission."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    waiting, release = Event(), Event()
    threads: list[int] = []

    def task(uid: int) -> SimpleNamespace:
        del uid
        threads.append(get_ident())
        waiting.set()
        assert release.wait(5)
        return SimpleNamespace(status="succeeded", enqueued_at=fixture.stamp)

    fixture.client.get_task.side_effect = task
    worker = SearchWorker(fixture.writer, Event())
    with worker:
        try:
            assert waiting.wait(5)
            fixture.publication.publish(
                [
                    fixture.publication.record("one", {"id": "one", "content": "newer"}),
                    fixture.publication.record("two"),
                ]
            )
            for _ in range(100):
                worker.notify()
        finally:
            release.set()
    assert worker.thread is not None and not worker.thread.is_alive()
    assert threads and set(threads) == {worker.thread.ident}
    assert get_ident() not in threads
    assert len(fixture.documents) == 2
    assert fixture.index.add_documents_json.call_count == 2
    fixture.index.get_documents.assert_not_called()
    with database.read() as session:
        assert all(row.confirmed == row.desired for row in session.scalars(select(SearchRecordRow)))


def test_final_notification_after_empty_read_is_not_lost(database: Database) -> None:
    """A final publication arriving just after a drain's empty read gets another pass."""
    fixture = SearchFixture(database)
    empty, release = Event(), Event()
    pending = fixture.writer.pending
    calls = 0

    def paused_pending(client: Client) -> JsonObject:
        nonlocal calls
        result = pending(client)
        calls += 1
        if calls == 1:
            empty.set()
            assert release.wait(5)
        return result

    fixture.writer.pending = paused_pending
    with SearchWorker(fixture.writer, Event()) as worker:
        try:
            assert empty.wait(5)
            fixture.publication.publish([fixture.publication.record("last")])
            worker.notify()
        finally:
            release.set()
    assert calls >= 2
    assert len(fixture.documents) == 1


def test_cancellation_retains_submission_for_next_worker(database: Database) -> None:
    """Stop polling promptly and acknowledge the saved task on the next run without resending."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    polling, cancellation = Event(), Event()

    def task(uid: int) -> SimpleNamespace:
        del uid
        polling.set()
        return SimpleNamespace(status="processing", enqueued_at=fixture.stamp)

    fixture.client.get_task.side_effect = task
    with SearchWorker(fixture.writer, cancellation) as worker:
        assert polling.wait(5)
        cancellation.set()
    assert worker.thread is not None and not worker.thread.is_alive()
    with database.read() as session:
        index = session.get(SearchIndexRow, 1)
        state = session.scalar(select(SearchRecordRow))
        assert index is not None and index.task_id is not None
        assert state is not None and state.confirmed is None

    def completed_task(uid: int) -> SimpleNamespace:
        del uid
        return SimpleNamespace(status="succeeded", enqueued_at=fixture.stamp)

    fixture.client.get_task.side_effect = completed_task
    with SearchWorker(fixture.writer, Event()):
        pass
    assert fixture.index.add_documents_json.call_count == 1
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.confirmed == state.desired


@pytest.mark.parametrize("failure", ["transport", "task", "unexpected"])
def test_failures_preserve_work_and_do_not_block_shutdown(
    database: Database, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    """Offline services and failed tasks leave recoverable state without escaping the worker."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    if failure == "transport":
        fixture.client.get_version.side_effect = MeilisearchCommunicationError("private-token")
    elif failure == "task":
        fixture.status = "failed"
    else:
        fixture.client.get_version.side_effect = RuntimeError("private-token")
    with SearchWorker(fixture.writer, Event()) as worker:
        worker.notify()
    assert worker.thread is not None and not worker.thread.is_alive()
    assert fixture.client.get_version.call_count == 1
    assert "private-token" not in caplog.text
    assert "collection is unaffected" in caplog.text
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.confirmed is None
        if failure == "task":
            assert state.failure


def test_disabled_search_has_no_worker_or_requests(database: Database) -> None:
    fixture = SearchFixture(database)
    fixture.backend.enabled = False
    with SearchWorker(fixture.writer, Event()) as worker:
        worker.notify()
    assert worker.thread is None
    assert not fixture.client.mock_calls


def test_worker_drains_thousands_of_records_in_bounded_batches(database: Database) -> None:
    """A large target drains completely without a remote scan or a time-limited partial pass."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record(str(i)) for i in range(1001)])
    with SearchWorker(fixture.writer, Event()):
        pass
    assert len(fixture.documents) == 1001
    assert fixture.index.add_documents_json.call_count == 5
    fixture.index.get_documents.assert_not_called()
    with database.read() as session:
        assert all(row.confirmed == row.desired for row in session.scalars(select(SearchRecordRow)))


def test_run_continues_collection_then_joins_and_scopes_worker_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Dispatch returns while indexing is busy; the run completes only after confirmations."""
    runner = RunnerFixture()
    fixture = SearchFixture(runner.database)
    runner.service.search.backend, runner.service.search.writer = fixture.backend, fixture.writer
    waiting, dispatched, release = Event(), Event(), Event()
    dispatch = runner.service.dispatch

    def task(uid: int) -> SimpleNamespace:
        del uid
        waiting.set()
        assert release.wait(5)
        return SimpleNamespace(status="succeeded", enqueued_at=fixture.stamp)

    def observed_dispatch(
        prepared: PreparedProfile, run: ProfileRun, control: RunControl
    ) -> list[AttemptResult]:
        result = dispatch(prepared, run, control)
        dispatched.set()
        return result

    fixture.client.get_task.side_effect = task
    monkeypatch.setattr(runner.service, "dispatch", observed_dispatch)
    monkeypatch.setattr(
        logging.getLogger("audre"),
        "handlers",
        [EventLogHandler(SecretRedactor(), logging.NullHandler(), debug=False)],
    )
    caplog.set_level(logging.INFO, logger="audre")
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(runner.service.run, "default")
            try:
                assert dispatched.wait(5)
                assert waiting.wait(5)
                assert not result.done()
            finally:
                release.set()
            run = result.result(timeout=5)
        assert run.run.outcome == Outcome.SUCCEEDED
        with runner.database.read() as session:
            events = list(
                session.scalars(
                    select(EventRow).where(
                        EventRow.message.like("Search indexing:%records confirmed")
                    )
                )
            )
            assert events and all(event.run_id == str(run.run.id.value) for event in events)
            assert all(event.profile == "default" and event.attempt_id is None for event in events)
            assert all(
                row.confirmed == row.desired for row in session.scalars(select(SearchRecordRow))
            )
    finally:
        runner.database.close()


@pytest.mark.parametrize("cancel", [False, True])
def test_busy_writer_is_waited_for_without_service_failure(
    database: Database, caplog: pytest.LogCaptureFixture, cancel: bool
) -> None:
    """Index ownership contention neither drops a wake-up nor marks the server unavailable."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    busy, cancellation = Event(), Event()
    drain = fixture.writer.drain

    def observed_drain(cancellation: Event | None = None) -> JsonObject:
        try:
            return drain(cancellation)
        except OwnershipUnavailable:
            busy.set()
            raise

    fixture.writer.drain = observed_drain
    worker = SearchWorker(fixture.writer, cancellation)
    try:
        with Ownership(database).search(fixture.writer.identity()):
            worker.__enter__()
            assert busy.wait(5)
            assert not fixture.client.mock_calls
            if cancel:
                cancellation.set()
    finally:
        worker.__exit__(None, None, None)
    assert not any(record.levelno >= logging.WARNING for record in caplog.records)
    assert fixture.backend.retry_at == 0
    assert len(fixture.documents) == (0 if cancel else 1)


def test_exceptional_exit_cancels_and_joins_worker(database: Database) -> None:
    """Collection exceptions cannot leave a thread using the database after the run exits."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    polling, cancellation = Event(), Event()

    def task(uid: int) -> SimpleNamespace:
        del uid
        polling.set()
        return SimpleNamespace(status="processing", enqueued_at=fixture.stamp)

    fixture.client.get_task.side_effect = task
    worker = SearchWorker(fixture.writer, cancellation)
    with pytest.raises(RuntimeError, match="collection failed"):
        with worker:
            assert polling.wait(5)
            raise RuntimeError("collection failed")
    assert cancellation.is_set()
    assert worker.thread is not None and not worker.thread.is_alive()


def test_interrupt_during_final_join_cancels_waiting(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl-C during the final drain leaves the submitted task recoverable and joins cleanly."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    polling, cancellation = Event(), Event()

    def task(uid: int) -> SimpleNamespace:
        del uid
        polling.set()
        return SimpleNamespace(status="processing", enqueued_at=fixture.stamp)

    fixture.client.get_task.side_effect = task
    with SearchWorker(fixture.writer, cancellation) as worker:
        assert polling.wait(5)
        assert worker.thread is not None
        join = worker.thread.join
        interrupted = False

        def interrupt_join(timeout: float | None = None) -> None:
            nonlocal interrupted
            if not interrupted:
                interrupted = True
                raise KeyboardInterrupt
            join(timeout)

        monkeypatch.setattr(worker.thread, "join", interrupt_join)
    assert cancellation.is_set()
    assert worker.thread is not None and not worker.thread.is_alive()
