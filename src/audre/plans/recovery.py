"""Reconcile abandoned audit states using exclusive ownership and durable publication evidence."""

from __future__ import annotations

from datetime import datetime
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.domain.contracts import AttemptId, Event, Outcome, RunId
from audre.storage.tables import RunRow, AttemptRow, AttemptEntityRow, PublicationRow


@dataclass
class ExecutionSnapshot:
    """Detach retained audit facts from the database before emitting reconciliation events."""

    id: str
    plan: str
    outcome: Outcome
    entities: list[str]
    committed: bool
    parent_attempt_id: str | None
    target_count: int

    def resolved(self, attempts: list[ExecutionSnapshot]) -> Outcome:
        """Require every planned target before confirming a parent plan's success."""
        if self.outcome.terminal:
            return self.outcome
        if self.target_count:
            children = [item for item in attempts if item.parent_attempt_id == self.id]
            if len(children) != self.target_count:
                return Outcome.INTERRUPTED
            states = {child.resolved(attempts) for child in children}
            for outcome in (
                Outcome.FAILED,
                Outcome.CANCELLED,
                Outcome.INTERRUPTED,
                Outcome.DEFERRED,
            ):
                if outcome in states:
                    return outcome
            return Outcome.SUCCEEDED
        return Outcome.SUCCEEDED if self.committed else Outcome.INTERRUPTED


class CrashRecovery:
    """Inspect only the profile whose exclusive lease is held by the new invocation."""

    def __init__(self, writer: EventWriter) -> None:
        self.writer: EventWriter = writer
        self.audit: AuditLifecycle = AuditLifecycle(writer)

    def reconcile(self, config_reference: str, host: str, now: datetime) -> None:
        """Finish stale statuses without reconstructing steps or changing committed source data."""
        terminal = [str(outcome) for outcome in Outcome if outcome.terminal]
        with self.writer.database.read() as session:
            runs = session.scalars(
                select(RunRow).where(
                    RunRow.config_reference == config_reference,
                    RunRow.owner_host == host,
                    RunRow.outcome.not_in(terminal),
                )
            ).all()
            snapshots = []
            for run in runs:
                attempts = session.scalars(
                    select(AttemptRow).where(AttemptRow.run_id == run.id)
                ).all()
                values = []
                for attempt in attempts:
                    entities = list(
                        session.scalars(
                            select(AttemptEntityRow.entity).where(
                                AttemptEntityRow.attempt_id == attempt.id
                            )
                        )
                    )
                    committed = (
                        session.scalar(
                            select(PublicationRow.id).where(PublicationRow.attempt_id == attempt.id)
                        )
                        is not None
                    )
                    values.append(
                        ExecutionSnapshot(
                            attempt.id,
                            attempt.plan,
                            Outcome(attempt.outcome),
                            entities,
                            committed,
                            attempt.parent_attempt_id,
                            attempt.target_count,
                        )
                    )
                snapshots.append((run.id, run.profile, values))
        for identifier, profile, attempts in snapshots:
            run_id = RunId(value=UUID(identifier))

            def parent_last(item: ExecutionSnapshot) -> bool:
                """Reconcile child attempts before their parent plan."""
                return item.parent_attempt_id is None

            for attempt in sorted(attempts, key=parent_last):
                if attempt.outcome.terminal:
                    continue
                outcome = attempt.resolved(attempts)
                self.audit.transition(
                    Event(
                        occurred_at=now,
                        severity="info" if outcome == Outcome.SUCCEEDED else "warning",
                        operation="attempt.reconciled",
                        message=(
                            "Execution completion confirmed"
                            if outcome == Outcome.SUCCEEDED
                            else "Previous execution did not complete successfully"
                        ),
                        run_id=run_id,
                        attempt_id=AttemptId(value=UUID(attempt.id)),
                        profile=profile,
                        plan=attempt.plan,
                        entities=attempt.entities,
                        outcome=outcome,
                    )
                )
            self.audit.transition(
                Event(
                    occurred_at=now,
                    severity="warning",
                    operation="run.reconciled",
                    message="Previous run ended without a terminal audit event",
                    run_id=run_id,
                    profile=profile,
                    outcome=Outcome.INTERRUPTED,
                )
            )
