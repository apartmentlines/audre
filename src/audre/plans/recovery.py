"""Reconcile abandoned audit states using exclusive ownership and durable publication evidence."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.domain.contracts import AttemptId, Event, Outcome, RunId
from audre.storage.tables import RunRow, AttemptRow, AttemptEntityRow, PublicationRow


class CrashRecovery:
    """Inspect only the profile whose exclusive lease is held by the new invocation."""

    def __init__(self, writer: EventWriter) -> None:
        self.writer = writer
        self.audit = AuditLifecycle(writer)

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
                    values.append((attempt.id, attempt.plan, attempt.outcome, entities, committed))
                snapshots.append((run.id, run.profile, values))
        for identifier, profile, attempts in snapshots:
            run_id = RunId(value=UUID(identifier))
            for attempt_id, plan, outcome, entities, committed in attempts:
                if Outcome(outcome).terminal:
                    continue
                self.audit.transition(
                    Event(
                        occurred_at=now,
                        severity="info" if committed else "warning",
                        operation="attempt.reconciled",
                        message=(
                            "Publication commit confirmed"
                            if committed
                            else "Previous execution interrupted"
                        ),
                        run_id=run_id,
                        attempt_id=AttemptId(value=UUID(attempt_id)),
                        profile=profile,
                        plan=plan,
                        entities=entities,
                        outcome=Outcome.SUCCEEDED if committed else Outcome.INTERRUPTED,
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
