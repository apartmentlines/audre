"""Read incremental diagnostics and scoped execution summaries without controlling work."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from pydantic import JsonValue

from sqlalchemy import Select, exists, func, select
from sqlalchemy.orm import Session

from audre.domain.contracts import JsonObject
from audre.domain.queries import DiagnosticQuery, EventPage
from audre.storage.cursors import Cursor, CursorCodec
from audre.storage.database import Database
from audre.storage.tables import (
    ArtifactRow,
    AttemptEntityRow,
    AttemptRow,
    EventEntityRow,
    EventRow,
    RunRow,
)


class DiagnosticQueries:
    """Offer trusted local reads or explicitly entity-limited remote observations."""

    def __init__(self, database: Database, state_dir: Path | None = None) -> None:
        self.database = database
        self.artifact_root = (
            state_dir.resolve() / "diagnostics" / "artifacts" if state_dir else None
        )

    def events(
        self, request: DiagnosticQuery, *, allowed_entities: frozenset[str] | None = None
    ) -> EventPage:
        """Return stable event-ID pages; entity scope applies before any selection."""
        filters = request.model_dump(mode="json", exclude={"cursor", "page_size"})
        filters["database"] = self.database.cursor_identity()
        fingerprint = CursorCodec.fingerprint(filters, allowed_entities)
        with self.database.read() as session:
            maximum = max(
                session.scalar(select(func.max(EventRow.id))) or 0, request.after_event_id
            )
            cursor = (
                CursorCodec.decode(request.cursor, "events", fingerprint, None)
                if request.cursor
                else Cursor(
                    kind="events",
                    fingerprint=fingerprint,
                    horizon=maximum,
                    last=request.after_event_id,
                )
            )
            statement = (
                self._event_filter(request, allowed_entities)
                .where(
                    EventRow.id > max(cursor.last, request.after_event_id),
                    EventRow.id <= cursor.horizon,
                )
                .order_by(EventRow.id)
                .limit(request.page_size + 1)
            )
            rows = list(session.scalars(statement))
            more = len(rows) > request.page_size
            rows = rows[: request.page_size]
            next_cursor = (
                CursorCodec.encode(
                    Cursor(
                        kind="events",
                        fingerprint=fingerprint,
                        horizon=cursor.horizon,
                        last=rows[-1].id,
                    )
                )
                if more
                else None
            )
            return EventPage(
                events=[self._event(session, row, allowed_entities) for row in rows],
                next_cursor=next_cursor,
                next_after_event_id=rows[-1].id if more else cursor.horizon,
                snapshot_event_id=cursor.horizon,
            )

    def _event_filter(
        self, request: DiagnosticQuery, allowed: frozenset[str] | None
    ) -> Select[EventRow]:
        """Apply record-level authorization before time, profile or severity filters."""
        statement = select(EventRow)
        if allowed is not None:
            statement = statement.where(
                exists(
                    select(EventEntityRow.event_id).where(
                        EventEntityRow.event_id == EventRow.id, EventEntityRow.entity.in_(allowed)
                    )
                )
            )
        if request.entities:
            statement = statement.where(
                exists(
                    select(EventEntityRow.event_id).where(
                        EventEntityRow.event_id == EventRow.id,
                        EventEntityRow.entity.in_(request.entities),
                    )
                )
            )
        for column, value in (
            (EventRow.run_id, str(request.run_id) if request.run_id else None),
            (EventRow.profile, request.profile),
            (EventRow.plan, request.plan),
            (EventRow.site, request.site),
            (EventRow.severity, request.severity),
            (EventRow.category, request.category),
            (EventRow.outcome, request.outcome),
        ):
            if value is not None:
                statement = statement.where(column == value)
        if request.since is not None:
            statement = statement.where(EventRow.occurred_at >= request.since)
        if request.until is not None:
            statement = statement.where(EventRow.occurred_at < request.until)
        return statement

    def _event(self, session: Session, row: EventRow, allowed: frozenset[str] | None) -> JsonObject:
        """Hide unscoped/mixed details while retaining permitted entity-specific evidence."""
        scopes = list(
            session.scalars(select(EventEntityRow).where(EventEntityRow.event_id == row.id))
        )
        mixed = allowed is not None and any(scope.entity not in allowed for scope in scopes)
        selected = [scope for scope in scopes if allowed is None or scope.entity in allowed]
        artifacts: list[JsonValue] = (
            []
            if mixed
            else [
                self._artifact(artifact)
                for artifact in session.scalars(
                    select(ArtifactRow)
                    .where(ArtifactRow.event_id == row.id)
                    .order_by(ArtifactRow.id)
                )
            ]
        )
        return {
            "id": row.id,
            "occurred_at": row.occurred_at.isoformat(),
            "run_id": row.run_id,
            "attempt_id": row.attempt_id,
            "profile": None if mixed else row.profile,
            "plan": None if mixed else row.plan,
            "site": None if mixed else row.site,
            "step": None if mixed else row.step,
            "severity": row.severity,
            "category": row.category,
            "outcome": row.outcome,
            "operation": "scoped_event" if mixed else row.operation,
            "message": "Details restricted to permitted entities" if mixed else row.message,
            "details": {} if mixed else row.details,
            "entities": [scope.entity for scope in selected],
            "entity_details": {scope.entity: scope.details for scope in selected},
            "retry_number": row.retry_number,
            "next_retry_at": row.next_retry_at.isoformat() if row.next_retry_at else None,
            "artifacts": artifacts,
            "restricted_details": mixed,
        }

    def _artifact(self, row: ArtifactRow) -> JsonObject:
        """Report actual managed-file availability without exposing filesystem paths."""
        availability = row.availability
        if availability == "available":
            path = (
                (self.artifact_root / row.relative_path).resolve() if self.artifact_root else None
            )
            if (
                path is None
                or self.artifact_root is None
                or not path.is_relative_to(self.artifact_root)
                or not path.is_file()
            ):
                availability = "unavailable"
        return {"id": row.id, "kind": row.kind, "availability": availability, "active": row.active}

    def status(
        self, request: DiagnosticQuery, *, allowed_entities: frozenset[str] | None = None
    ) -> list[JsonObject]:
        """Show bounded recent runs and attempts with separate warning/error counts.

        The local diagnostic service reconciles abandoned owners before these
        reads, which never start, resume or retry execution.
        """
        with self.database.read() as session:
            events = self._event_filter(
                request.model_copy(update={"outcome": None}), allowed_entities
            )
            matching_runs = events.with_only_columns(EventRow.run_id).where(
                EventRow.run_id.is_not(None)
            )
            runs = (
                select(RunRow)
                .where(RunRow.id.in_(matching_runs))
                .order_by(RunRow.started_at.desc(), RunRow.id)
            )
            result: list[JsonObject] = []
            for run in session.scalars(runs):
                summary = self._run(session, run, request, allowed_entities)
                if (
                    request.outcome
                    and not summary["attempts"]
                    and (allowed_entities is not None or run.outcome != request.outcome)
                ):
                    continue
                result.append(summary)
                if len(result) >= request.page_size:
                    break
            return result

    def _run(
        self,
        session: Session,
        run: RunRow,
        request: DiagnosticQuery,
        allowed: frozenset[str] | None,
    ) -> JsonObject:
        """Derive summaries from only the caller's scoped events and attempts."""
        event_rows = list(
            session.scalars(
                self._event_filter(request.model_copy(update={"outcome": None}), allowed)
                .where(EventRow.run_id == run.id)
                .order_by(EventRow.id)
            )
        )
        counts = Counter(row.severity for row in event_rows)
        attempts: list[JsonValue] = []
        statement = select(AttemptRow).where(AttemptRow.run_id == run.id)
        if request.plan is not None:
            statement = statement.where(AttemptRow.plan == request.plan)
        for attempt in session.scalars(statement.order_by(AttemptRow.started_at, AttemptRow.id)):
            entities = set(
                session.scalars(
                    select(AttemptEntityRow.entity).where(AttemptEntityRow.attempt_id == attempt.id)
                )
            )
            visible = entities if allowed is None else entities & allowed
            if request.entities:
                visible &= set(request.entities)
            if (allowed is not None or request.entities) and not visible:
                continue
            scoped_events = list(
                session.scalars(
                    self._event_filter(DiagnosticQuery(entities=request.entities), allowed)
                    .where(EventRow.attempt_id == attempt.id)
                    .order_by(EventRow.id)
                )
            )
            partial = allowed is not None and not entities <= visible
            states = [row.outcome for row in scoped_events if row.outcome is not None]
            outcome = (states[-1] if states else "unknown") if partial else attempt.outcome
            if request.outcome is not None and outcome != request.outcome:
                continue
            attempts.append(
                {
                    "id": attempt.id,
                    "plan": attempt.plan,
                    "entities": [name for name in sorted(visible)],
                    "outcome": outcome,
                    "started_at": attempt.started_at.isoformat(),
                    "finished_at": (
                        attempt.finished_at.isoformat()
                        if attempt.finished_at and not partial
                        else None
                    ),
                    "retry_count": max((row.retry_number or 0 for row in scoped_events), default=0),
                    "next_retry_at": (
                        scoped_events[-1].next_retry_at.isoformat()
                        if scoped_events
                        and scoped_events[-1].next_retry_at
                        and outcome == "retrying"
                        else None
                    ),
                }
            )
        return {
            "id": run.id,
            "profile": run.profile,
            "started_at": run.started_at.isoformat(),
            "finished_at": (
                run.finished_at.isoformat() if run.finished_at and allowed is None else None
            ),
            "outcome": run.outcome if allowed is None else "scoped",
            "attempts": attempts,
            "attempt_count": len(attempts),
            "warning_count": counts["warning"],
            "error_count": counts["error"],
        }
