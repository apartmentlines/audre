"""Verify replay-to-live transitions, terminal control and idle blocking behavior."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event as Signal
from time import monotonic

import pytest
from sqlalchemy import event as sqlalchemy_event

from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.follow import EventFollower
from audre.diagnostics.notifications import EventSubscription, NotificationClient
from audre.diagnostics.reader import EventReader
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.transport import NotificationEndpoint
from audre.domain.contracts import Event, Outcome
from audre.domain.event_queries import LocalEventQuery
from audre.storage.database import Database


class FollowFixture:
    """Collect committed IDs without presenting unacknowledged batches."""

    @staticmethod
    def consume(
        follower: EventFollower, first_page: Signal | None = None, stop_after: int | None = None
    ) -> list[int]:
        """Acknowledge batches after consumption and optionally detach after enough rows."""
        seen: list[int] = []
        for scan in follower.pages():
            seen.extend(int(str(row["id"])) for row in scan.batch.events)
            follower.acknowledge(scan)
            if first_page is not None:
                first_page.set()
            if stop_after is not None and len(seen) >= stop_after:
                follower.stop()
        return seen

    @staticmethod
    def event(message: str) -> Event:
        """Return a standalone synthetic event."""
        return Event(
            occurred_at=datetime.now(UTC), severity="info", operation="test", message=message
        )


def test_healthy_idle_follow_does_not_query_database(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After catch-up a viewer blocks on its socket instead of querying on a timer."""
    waiting = Signal()
    original = EventSubscription.wait
    query_count = 0

    def mark_wait(subscription: EventSubscription) -> str:
        waiting.set()
        return original(subscription)

    def count_query(*args: object) -> None:
        del args
        nonlocal query_count
        query_count += 1

    monkeypatch.setattr(EventSubscription, "wait", mark_wait)
    sqlalchemy_event.listen(database.engine, "before_cursor_execute", count_query)
    follower = EventFollower(EventReader(database), LocalEventQuery(tail=0, follow=True))
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            result = worker.submit(FollowFixture.consume, follower)
            try:
                assert waiting.wait(5)
                baseline = query_count
                assert not Signal().wait(0.15)
                assert query_count == baseline
            finally:
                follower.stop()
            assert result.result(timeout=5) == []
        assert follower.reason == "detached"
    finally:
        follower.stop()
        sqlalchemy_event.remove(database.engine, "before_cursor_execute", count_query)


def test_run_completion_wakes_viewer_without_a_recorded_terminal_event(database: Database) -> None:
    """State-only completion still drains the final committed event boundary and exits."""
    writer = EventWriter(database, SecretRedactor(), "error")
    audit = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = audit.start_run("default", "test", 1, "test", "owner", now)
    follower = EventFollower(
        EventReader(database), LocalEventQuery(run_id=run.id.value, tail="all", follow=True)
    )
    ready = Signal()
    with ThreadPoolExecutor(max_workers=1) as worker:
        result = worker.submit(FollowFixture.consume, follower, ready)
        try:
            assert ready.wait(5)
            identifier = writer.append(
                Event(
                    occurred_at=now,
                    severity="error",
                    operation="test.failure",
                    message="Failure",
                    run_id=run.id,
                )
            )
            audit.transition(
                Event(
                    occurred_at=now,
                    severity="info",
                    operation="run.completed",
                    message="Done",
                    run_id=run.id,
                    outcome=Outcome.SUCCEEDED,
                )
            )
            assert result.result(timeout=5) == [identifier]
            assert follower.reason == "run_completed"
        finally:
            follower.stop()


def test_terminal_state_during_replay_does_not_skip_newer_final_events(database: Database) -> None:
    """Finishing an old snapshot must not exit before a later terminal commit's events."""
    writer = EventWriter(database, SecretRedactor())
    audit = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = audit.start_run("default", "test", 1, "test", "owner", now)
    writer.append(FollowFixture.event("unrelated"))
    writer.append(
        Event(
            occurred_at=now,
            severity="info",
            operation="step.started",
            message="Step",
            run_id=run.id,
        )
    )
    follower = EventFollower(
        EventReader(database),
        LocalEventQuery(run_id=run.id.value, tail="all", page_size=1, follow=True),
    )
    pages = follower.pages()
    try:
        first = next(pages)
        audit.transition(
            Event(
                occurred_at=now,
                severity="info",
                operation="run.completed",
                message="Done",
                run_id=run.id,
                outcome=Outcome.SUCCEEDED,
            )
        )
        rest = list(pages)
        seen = [row["operation"] for page in [first, *rest] for row in page.batch.events]
        assert seen == ["run.started", "step.started", "run.completed"]
        assert follower.reason == "run_completed"
    finally:
        follower.stop()
        pages.close()


def test_reconnect_resumes_from_acknowledged_position(database: Database) -> None:
    """Service death causes a new subscription and catch-up without replaying prior rows."""
    client = NotificationClient(NotificationEndpoint.for_database(database))
    writer = EventWriter(database, SecretRedactor())
    first_id = writer.append(FollowFixture.event("first"))
    follower = EventFollower(
        EventReader(database), LocalEventQuery(tail="all", follow=True), client=client
    )
    ready = Signal()
    with ThreadPoolExecutor(max_workers=1) as worker:
        result = worker.submit(FollowFixture.consume, follower, ready, 2)
        try:
            assert ready.wait(5)
            notifier = database.event_notifications
            assert notifier is not None
            broker = notifier.client.children[0]
            broker.kill()
            broker.wait(timeout=5)
            second_id = writer.append(FollowFixture.event("second"))
            assert result.result(timeout=10) == [first_id, second_id]
            assert follower.resume_cursor is not None
        finally:
            follower.stop()


def test_finite_history_never_connects_to_notification_service(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Historical inspection remains usable when no live transport is available."""
    writer = EventWriter(database, SecretRedactor())
    identifier = writer.append(FollowFixture.event("history"))

    def reject_connection(*args: object) -> None:
        del args
        raise AssertionError("Historical reads must not connect")

    monkeypatch.setattr(NotificationClient, "connect", reject_connection)
    follower = EventFollower(EventReader(database), LocalEventQuery(tail="all"))
    assert FollowFixture.consume(follower) == [identifier]
    assert follower.reason == "snapshot_complete"


def test_prepared_tail_keeps_its_boundary_before_first_display(database: Database) -> None:
    """Refining a paused view must not rewind past the original latest-N selection."""
    writer = EventWriter(database, SecretRedactor())
    for index in range(4):
        writer.append(FollowFixture.event(str(index)))
    follower = EventFollower(EventReader(database), LocalEventQuery(tail=1, follow=True))
    try:
        follower.prepare()
        assert follower.position == 3 and follower.resume_cursor
        refined = EventFollower(
            EventReader(database),
            LocalEventQuery(after_event_id=follower.position, severity="debug"),
        )
        assert FollowFixture.consume(refined) == [4]
    finally:
        follower.stop()


def test_history_and_new_only_viewers_receive_each_commit_promptly(database: Database) -> None:
    """Two subscribers independently drain to live with no timer delay or competing consumption."""
    writer = EventWriter(database, SecretRedactor())
    first = writer.append(FollowFixture.event("history"))
    history = EventFollower(EventReader(database), LocalEventQuery(tail="all", follow=True))
    live = EventFollower(EventReader(database), LocalEventQuery(tail=0, follow=True))
    ready_history, ready_live = Signal(), Signal()
    with ThreadPoolExecutor(max_workers=2) as workers:
        one = workers.submit(FollowFixture.consume, history, ready_history, 2)
        two = workers.submit(FollowFixture.consume, live, ready_live, 1)
        try:
            assert ready_history.wait(5) and ready_live.wait(5)
            start = monotonic()
            second = writer.append(FollowFixture.event("live"))
            assert one.result(timeout=2) == [first, second]
            assert two.result(timeout=2) == [second]
            assert monotonic() - start < 1
        finally:
            history.stop()
            live.stop()
