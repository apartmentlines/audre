"""Commit append-only diagnostic history independently of collected-record writes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.orm import Session

from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import AttemptId, Event, Outcome, PlanAttempt, ProfileRun, RunId
from audre.domain.errors import AudreError
from audre.storage.catalog import EntityCatalog
from audre.storage.database import Database
from audre.storage.tables import (
    ArtifactRow,
    AttemptEntityRow,
    AttemptRow,
    EventEntityRow,
    EventRow,
    RunRow,
)


class EventWriter:
    """Redact all values before opening an independent audit transaction."""

    def __init__(self, database: Database, redactor: SecretRedactor) -> None:
        self.database = database
        self.redactor = redactor

    def emit(self, event: Event) -> None:
        """Implement the diagnostic sink exposed to steps."""
        self.append(event)

    def append(self, event: Event) -> int:
        """Persist an event and its entity-specific details in a separate session."""
        with self.database.transaction() as session:
            identifier = self.write(session, event)
        logging.getLogger(__name__).debug(f"Persisted diagnostic event {identifier}")
        return identifier

    def write(self, session: Session, event: Event) -> int:
        """Write inside an audit-only transaction used for an atomic status transition."""
        values = event.model_dump(mode="json")
        for field in ("operation", "message", "details"):
            values[field] = self.redactor.data(values[field])
        values["entity_details"] = {
            entity: self.redactor.data(details) for entity, details in event.entity_details.items()
        }
        clean = Event.model_validate(values)
        row = EventRow(
            occurred_at=clean.occurred_at,
            run_id=str(clean.run_id.value) if clean.run_id else None,
            attempt_id=str(clean.attempt_id.value) if clean.attempt_id else None,
            profile=clean.profile,
            plan=clean.plan,
            step=clean.step,
            site=clean.site,
            severity=clean.severity,
            category=clean.category,
            operation=clean.operation,
            message=clean.message,
            outcome=clean.outcome,
            retry_number=clean.retry_number,
            next_retry_at=clean.next_retry_at,
            details=clean.details,
        )
        session.add(row)
        session.flush()
        for artifact in clean.artifacts:
            evidence = session.get(ArtifactRow, str(artifact.id))
            if evidence is None:
                raise AudreError("Cannot reference unknown diagnostic evidence")
            if evidence.event_id is not None:
                raise AudreError("Evidence already belongs to a diagnostic event")
            if evidence.run_id is not None and evidence.run_id != row.run_id:
                raise AudreError("Evidence belongs to a different run")
            evidence.event_id = row.id
        for entity in set(clean.entities):
            EntityCatalog().ensure_namespace(session, entity)
            session.add(
                EventEntityRow(
                    event_id=row.id, entity=entity, details=clean.entity_details.get(entity, {})
                )
            )
        return row.id


class AuditLifecycle:
    """Persist states and transitions without using audit rows to resume work."""

    def __init__(self, writer: EventWriter) -> None:
        self.writer = writer

    def start_run(
        self,
        profile: str,
        config_reference: str,
        owner_pid: int,
        owner_host: str,
        owner_token: str,
        now: datetime,
    ) -> ProfileRun:
        """Create one run and its initial event within an audit transaction."""
        run = ProfileRun(
            id=RunId(value=uuid4()), profile=profile, started_at=now, outcome=Outcome.RUNNING
        )
        with self.writer.database.transaction() as session:
            session.add(
                RunRow(
                    id=str(run.id.value),
                    profile=profile,
                    config_reference=self.writer.redactor.text(config_reference),
                    owner_pid=owner_pid,
                    owner_host=owner_host,
                    owner_token=owner_token,
                    started_at=now,
                    outcome=run.outcome,
                )
            )
            session.flush()
            self.writer.write(
                session,
                Event(
                    occurred_at=now,
                    severity="info",
                    operation="run.started",
                    message="Run started",
                    run_id=run.id,
                    profile=profile,
                    outcome=run.outcome,
                ),
            )
        return run

    def start_attempt(
        self, run: ProfileRun, plan: str, entities: list[str], now: datetime
    ) -> PlanAttempt:
        """Create one attempt and its explicit entity authorization scope."""
        attempt = PlanAttempt(
            id=AttemptId(value=uuid4()),
            run_id=run.id,
            plan=plan,
            entities=entities,
            started_at=now,
            outcome=Outcome.RUNNING,
        )
        with self.writer.database.transaction() as session:
            session.add(
                AttemptRow(
                    id=str(attempt.id.value),
                    run_id=str(run.id.value),
                    plan=plan,
                    started_at=now,
                    outcome=attempt.outcome,
                )
            )
            session.flush()
            for entity in set(entities):
                EntityCatalog().ensure_namespace(session, entity)
                session.add(AttemptEntityRow(attempt_id=str(attempt.id.value), entity=entity))
            self.writer.write(
                session,
                Event(
                    occurred_at=now,
                    severity="info",
                    operation="attempt.started",
                    message="Attempt started",
                    run_id=run.id,
                    attempt_id=attempt.id,
                    profile=run.profile,
                    plan=plan,
                    entities=entities,
                    outcome=attempt.outcome,
                ),
            )
        return attempt

    def transition(self, event: Event) -> None:
        """Commit a status change and its explanation while retaining prior events.

        A terminal attempt cannot resume; a later invocation creates new IDs.
        :raises AudreError: If the referenced audit scope is missing or terminal.
        """
        if event.run_id is None or event.outcome is None:
            raise AudreError("Status transitions require a run ID and outcome")
        with self.writer.database.transaction() as session:
            row: AttemptRow | RunRow | None
            if event.attempt_id is not None:
                row = session.get(AttemptRow, str(event.attempt_id.value))
                if row is None or row.run_id != str(event.run_id.value):
                    raise AudreError("Unknown plan attempt for this run")
            else:
                row = session.get(RunRow, str(event.run_id.value))
                if row is None:
                    raise AudreError("Unknown profile run")
            if Outcome(row.outcome).terminal:
                raise AudreError("A terminal execution cannot resume")
            row.outcome = event.outcome
            row.finished_at = event.occurred_at if event.outcome.terminal else None
            self.writer.write(session, event)


def utc_now() -> datetime:
    """Return an aware UTC instant for callers without an injected clock."""
    return datetime.now(UTC)
