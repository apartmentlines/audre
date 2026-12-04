"""Verify durable recording policy, lifecycle state and recursion-safe logging."""

from __future__ import annotations

from datetime import UTC, datetime
import io
import logging

import pytest
from sqlalchemy import select

from audre.diagnostics.context import EventContext
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.logging import EventLogging, EventLogHandler
from audre.diagnostics.redaction import RedactingFilter, SecretRedactor
from audre.domain.contracts import Event, Outcome
from audre.storage.database import Database
from audre.storage.tables import AttemptRow, EventRow, RunRow


def test_record_threshold_preserves_run_state_and_policy(database: Database) -> None:
    """Suppressing INFO must not suppress lifecycle state or its effective recording level."""
    writer = EventWriter(database, SecretRedactor(), "error")
    audit = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = audit.start_run("default", "test", 1, "test", "owner", now)
    attempt = audit.start_attempt(run, "collect", ["sample"], now)
    audit.transition(
        Event(
            occurred_at=now,
            severity="info",
            operation="attempt.completed",
            message="Done",
            run_id=run.id,
            attempt_id=attempt.id,
            outcome=Outcome.SUCCEEDED,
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
    with database.read() as session:
        assert list(session.scalars(select(EventRow))) == []
        stored_run = session.get(RunRow, str(run.id.value))
        stored_attempt = session.get(AttemptRow, str(attempt.id.value))
        assert stored_run is not None and stored_attempt is not None
        assert stored_run.record_level == "error"
        assert stored_run.outcome == stored_attempt.outcome == "succeeded"
    assert (
        writer.append(
            Event(occurred_at=now, severity="error", operation="test.failure", message="Failure")
        )
        is not None
    )


def test_attempt_target_is_redacted_before_event_storage(database: Database) -> None:
    """Target context added by the writer receives the same sanitization as event details."""
    writer = EventWriter(database, SecretRedactor(["private-target"]))
    audit = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = audit.start_run("default", "test", 1, "test", "owner", now)
    attempt = audit.start_attempt(
        run, "collect", ["sample"], now, target="https://example.test/private-target"
    )
    writer.emit(
        Event(
            occurred_at=now,
            severity="info",
            operation="collection.progress",
            message="Progress",
            run_id=run.id,
            attempt_id=attempt.id,
            entities=["sample"],
            details={"records": 1},
        )
    )
    with database.read() as session:
        events = list(
            session.scalars(select(EventRow).where(EventRow.attempt_id == str(attempt.id.value)))
        )
        assert len(events) == 2
        assert all(event.details["target"] == "https://example.test/[REDACTED]" for event in events)


def test_debug_bridge_records_once_independent_of_display_level(database: Database) -> None:
    """A bound logger stores DEBUG even when its unbound fallback displays only INFO."""
    stream = io.StringIO()
    redactor = SecretRedactor(["private"])
    fallback = logging.StreamHandler(stream)
    fallback.addFilter(RedactingFilter(redactor))
    handler = EventLogHandler(redactor, fallback, debug=False)
    logger = logging.Logger("selected.library", logging.DEBUG)
    logger.addHandler(handler)
    writer = EventWriter(database, redactor)
    bound = writer.bind(EventContext(plan="collect", entities=("sample",)))
    try:
        with EventLogging.bind(bound):
            logger.debug("Request metadata %s", "private")
            try:
                raise ValueError("password=hidden private")
            except ValueError:
                logger.exception("Request failed")
        assert stream.getvalue() == ""
        logger.info("Outside execution private")
        assert "[REDACTED]" in stream.getvalue()
        with database.read() as session:
            rows = list(session.scalars(select(EventRow).order_by(EventRow.id)))
            assert len(rows) == 2
            assert rows[0].severity == "debug" and rows[0].plan == "collect"
            assert "private" not in str(rows[0].details) + rows[0].message
            assert "hidden" not in str(rows[1].details)
            assert "ValueError" in str(rows[1].details)
    finally:
        handler.close()


def test_bridge_storage_failure_propagates_without_recursive_logging(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failed event write is explicit and cannot recursively report its own failure."""
    logger = logging.Logger("selected.library", logging.DEBUG)
    handler = EventLogHandler(SecretRedactor(), logging.NullHandler(), debug=True)
    logger.addHandler(handler)

    class FailingSink:
        """Simulate a failing store that itself invokes a selected logger."""

        def emit(self, event: Event) -> None:
            """Attempt recursive logging and then fail the accepted write."""
            del event
            logger.error("recursive secret content")
            raise RuntimeError("database unavailable")

    try:
        with EventLogging.bind(FailingSink()), pytest.raises(RuntimeError, match="unavailable"):
            logger.error("operation failed")
        output = capsys.readouterr().err
        assert "Recursive diagnostic logging was suppressed" in output
        assert "Could not persist" in output
        assert "secret content" not in output
        assert EventLogging.sink.get() is None
    finally:
        handler.close()
