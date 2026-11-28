"""Verify pre-persistence redaction, independent history and evidence availability."""

from __future__ import annotations

import io
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from audre.config.settings import DiagnosticsSettings
from audre.diagnostics.artifacts import ArtifactStore
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.redaction import RedactingFilter, SecretRedactor
from audre.domain.contracts import Event, Outcome
from audre.domain.errors import AudreError, ErrorCategory
from audre.storage.database import Database
from audre.storage.tables import ArtifactRow, AttemptRow, EntityRow, EventEntityRow, EventRow


def test_persisted_event_secrets_are_removed(database: Database) -> None:
    """Nested credential fields, headers and known secrets never reach database JSON/text."""
    writer = EventWriter(database, SecretRedactor(["private-value", "query-value"]))
    identifier = writer.append(
        Event(
            occurred_at=datetime.now(UTC),
            severity="error",
            operation="request.failed",
            message="private-value Bearer bearer-value https://user:pass@example.test/path?token=query-value",
            entities=["sample"],
            details={
                "password": "password-value",
                "nested": [{"cookies": "cookie-value", "description": "private-value"}],
                "traceback": "Cookie: session=session-value\nAuthorization: Basic basic-value",
            },
            entity_details={"sample": {"api_key": "entity-value", "count": 1}},
        )
    )
    with database.read() as session:
        row = session.get(EventRow, identifier)
        scoped = session.get(EventEntityRow, (identifier, "sample"))
        assert row is not None and scoped is not None
        output = row.message + json.dumps(row.details) + json.dumps(scoped.details)
        assert scoped.details["count"] == 1
        for secret in (
            "private-value",
            "bearer-value",
            "user:pass",
            "query-value",
            "password-value",
            "cookie-value",
            "session-value",
            "basic-value",
            "entity-value",
        ):
            assert secret not in output
        assert "[REDACTED]" in output


def test_entity_scope_keys_survive_matching_secret(database: Database) -> None:
    """Credential text resembling an entity name cannot corrupt its authorization scope."""
    writer = EventWriter(database, SecretRedactor(["sample"]))
    identifier = writer.append(
        Event(
            occurred_at=datetime.now(UTC),
            severity="warning",
            operation="login.required",
            message="sample",
            entities=["sample"],
            entity_details={"sample": {"message": "sample"}},
        )
    )
    with database.read() as session:
        row = session.get(EventEntityRow, (identifier, "sample"))
        assert row is not None and row.details == {"message": "[REDACTED]"}


def test_logging_redacts_message_arguments_and_exception() -> None:
    """Handler output cannot recover secrets from deferred formatting or traceback."""
    stream = io.StringIO()
    logger = logging.Logger("isolated-test")
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter(SecretRedactor(["known-secret"])))
    logger.addHandler(handler)
    try:
        raise ValueError("password=unknown-secret known-secret")
    except ValueError:
        logger.exception("Failed with %s", "known-secret")
    output = stream.getvalue()
    assert "known-secret" not in output and "unknown-secret" not in output
    assert "ValueError" in output and "Traceback" in output


def test_warning_recovery_retry_and_rollback_history(database: Database) -> None:
    """Recovered login warnings and retry metadata survive a later publication failure."""
    writer = EventWriter(database, SecretRedactor())
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("default", "isolated", 1, "test", "owner", now)
    attempt = lifecycle.start_attempt(run, "collect", ["sample"], now)
    warning = Event(
        occurred_at=now,
        severity="warning",
        operation="login.required",
        message="Login required",
        run_id=run.id,
        attempt_id=attempt.id,
        entities=["sample"],
        category=ErrorCategory.AUTHENTICATION,
        outcome=Outcome.AWAITING_LOGIN,
    )
    lifecycle.transition(warning)
    lifecycle.transition(
        Event(
            occurred_at=now,
            severity="info",
            operation="login.recovered",
            message="Login verified",
            run_id=run.id,
            attempt_id=attempt.id,
            entities=["sample"],
            outcome=Outcome.RUNNING,
        )
    )
    lifecycle.transition(
        Event(
            occurred_at=now,
            severity="warning",
            operation="request.retry",
            message="Retry scheduled",
            run_id=run.id,
            attempt_id=attempt.id,
            entities=["sample"],
            outcome=Outcome.RETRYING,
            category=ErrorCategory.TRANSIENT,
            retry_number=1,
            next_retry_at=now + timedelta(seconds=2),
        )
    )
    with pytest.raises(RuntimeError), database.transaction() as session:
        session.add(EntityRow(name="rolled_back"))
        session.flush()
        raise RuntimeError("publication failed")
    lifecycle.transition(
        Event(
            occurred_at=now,
            severity="error",
            operation="attempt.failed",
            message="Retries exhausted",
            run_id=run.id,
            attempt_id=attempt.id,
            entities=["sample"],
            outcome=Outcome.FAILED,
            category=ErrorCategory.EXHAUSTED,
        )
    )
    with database.read() as session:
        events = list(session.scalars(select(EventRow).order_by(EventRow.id)))
        assert len(events) == 6
        assert events[2].category == ErrorCategory.AUTHENTICATION
        assert events[2].severity == "warning"
        assert events[3].operation == "login.recovered"
        assert events[4].next_retry_at == now + timedelta(seconds=2)
        assert session.get(EntityRow, "rolled_back") is None
        stored = session.get(AttemptRow, str(attempt.id.value))
        assert stored is not None and stored.outcome == "failed" and stored.finished_at == now
    with pytest.raises(AudreError, match="cannot resume"):
        lifecycle.transition(warning)


def test_capture_controls_and_expired_evidence(database: Database, tmp_path: Path) -> None:
    """Opt-in evidence excludes login pages and distinguishes missing from expired files."""
    settings = DiagnosticsSettings()
    store = ArtifactStore(tmp_path, database, settings, SecretRedactor(["private-value"]))
    now = datetime.now(UTC)
    with pytest.raises(AudreError, match="disabled"):
        store.write_text("snapshot", "private-value", now)
    settings.snapshots = True
    with pytest.raises(AudreError, match="Authentication"):
        store.write_text("snapshot", "private-value", now, authentication_page=True)
    reference = store.write_text("snapshot", "private-value", now)
    writer = EventWriter(database, SecretRedactor())
    event_id = writer.append(
        Event(
            occurred_at=now,
            severity="info",
            operation="evidence.saved",
            message="Snapshot saved",
            artifacts=[reference],
        )
    )
    with database.read() as session:
        row = session.get(ArtifactRow, str(reference.id))
        assert row is not None and row.event_id == event_id
        path = store.path(row.relative_path)
        assert path.read_text() == "[REDACTED]"
        assert path.stat().st_mode & 0o777 == 0o600
        assert row.expires_at == now + timedelta(days=7)
    assert store.reference(reference.id).availability == "available"
    path.unlink()
    assert store.reference(reference.id).availability == "unavailable"
    with database.transaction() as session:
        row = session.get(ArtifactRow, str(reference.id))
        assert row is not None
        row.availability = "expired"
    assert store.reference(reference.id).availability == "expired"
    with pytest.raises(AudreError, match="escapes"):
        store.path("../../outside")
