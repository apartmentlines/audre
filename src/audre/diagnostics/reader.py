"""Read bounded snapshots and incremental event pages from committed durable history."""

from __future__ import annotations

from pathlib import Path
from dataclasses import dataclass

from sqlalchemy import Select, and_, exists, func, or_, select
from sqlalchemy.orm import Session

from audre.diagnostics.cursors import EventCursorCodec
from audre.diagnostics.projection import EventProjection
from audre.diagnostics.stream import EventStream
from audre.domain.contracts import JsonObject, Outcome
from audre.domain.errors import ConfigurationError
from audre.domain.event_queries import EventBatch, EventNotice, EventQuery, LocalEventQuery
from audre.domain.severity import Severity
from audre.storage.cursors import CursorCodec
from audre.storage.database import Database
from audre.storage.target_queries import TargetQueries
from audre.storage.observation_scope import ObservationScope
from audre.storage.tables import (
    AttemptEntityRow,
    AttemptRow,
    EventEntityRow,
    EventGapRow,
    EventRow,
    RunRow,
)


@dataclass(frozen=True)
class EventScan:
    """Keep local scan/control state separate from the public authorized event page."""

    batch: EventBatch
    position: int
    high_water: int
    checkpoint: str
    start_position: int
    start_checkpoint: str
    run_outcome: Outcome | None = None


class EventReader:
    """Share selection, authorization and continuations across all event consumers."""

    def __init__(self, database: Database, state_dir: Path | None = None) -> None:
        self.database: Database = database
        root = state_dir.resolve() / "diagnostics" / "artifacts" if state_dir else None
        self.projection: EventProjection = EventProjection(root)

    def events(
        self,
        request: EventQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> EventBatch:
        """Read at most one bounded page; never wait for future events.

        :param allowed_entities: Freshly authorized scope; None means trusted local access.
        :param principal: Stable authenticated identity including credential generation.
        :raises ConfigurationError: If continuation, selection or scope is invalid.
        """
        return self.scan(request, allowed_entities=allowed_entities, principal=principal).batch

    def scan(
        self,
        request: EventQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> EventScan:
        """Return page and local control boundary from the same database snapshot."""
        request = type(request).model_validate(request.model_dump())
        if (
            allowed_entities is not None
            and (set(request.entities) | {item.entity for item in request.targets})
            - allowed_entities
        ):
            raise ConfigurationError("Entity access denied")
        visible = allowed_entities
        if visible is not None and request.entities:
            visible = visible & frozenset(request.entities)
        filters = request.filters() | {"principal": principal}
        fingerprint = CursorCodec.fingerprint(filters, allowed_entities)
        with self.database.read() as session:
            state = EventStream.state(session)
            codec = EventCursorCodec(state, fingerprint)
            statement = self.statement(request, visible)
            self.validate_attempt(session, request, allowed_entities)
            last, horizon = self.boundary(session, request, statement, codec)
            rows = list(
                session.scalars(
                    statement.where(
                        EventRow.id > last,
                        EventRow.id <= horizon,
                    )
                    .order_by(EventRow.id)
                    .limit(request.page_size + 1)
                )
            )
            more = len(rows) > request.page_size
            rows = rows[: request.page_size]
            scanned = rows[-1].id if more else horizon
            notices = self.gap_notices(session, last, scanned, request, visible)
            notices.extend(self.recording_notices(session, rows, request, visible))
            if request.targets:
                notices.append(
                    EventNotice(
                        code="target_attribution",
                        message="Events without explicit stored target attribution are omitted; broaden the query to inspect historical unassigned evidence.",
                    )
                )
            batch = EventBatch(
                events=[self.projection.event(session, row, visible) for row in rows],
                next_cursor=codec.encode(scanned, horizon) if more else None,
                resume_cursor=None if more else codec.encode(scanned),
                notices=notices,
            )
            ObservationScope.bounded(batch, request.max_response_bytes)
            run_outcome = None
            if request.run_id is not None and allowed_entities is None:
                run = session.get(RunRow, str(request.run_id))
                if run is not None:
                    run_outcome = Outcome(run.outcome)
                elif isinstance(request, LocalEventQuery) and request.follow:
                    raise ConfigurationError("Cannot follow an unknown run")
            return EventScan(
                batch,
                scanned,
                state.high_water,
                codec.encode(scanned),
                last,
                codec.encode(last),
                run_outcome,
            )

    @staticmethod
    def validate_attempt(
        session: Session, request: EventQuery, allowed: frozenset[str] | None
    ) -> None:
        """Reject local mismatches without creating a remote identity existence oracle."""
        if allowed is None and request.run_id and request.attempt_id:
            attempt = session.get(AttemptRow, str(request.attempt_id))
            if attempt is not None and attempt.run_id != str(request.run_id):
                raise ConfigurationError("Attempt does not belong to the supplied run")

    @staticmethod
    def boundary(
        session: Session,
        request: EventQuery,
        statement: Select[EventRow],
        codec: EventCursorCodec,
    ) -> tuple[int, int]:
        """Resolve initial selection or protected continuation within this snapshot."""
        if request.cursor or request.resume:
            position = codec.decode(
                request.cursor or request.resume or "", snapshot=request.cursor is not None
            )
            return position.last, (
                position.horizon if position.horizon is not None else codec.maximum
            )
        if isinstance(request, LocalEventQuery) and request.after_event_id is not None:
            if request.after_event_id > codec.maximum:
                raise ConfigurationError("Event position exceeds the committed stream boundary")
            return request.after_event_id, codec.maximum
        tail = request.initial_tail
        if tail == "all":
            return 0, codec.maximum
        if tail == 0:
            return codec.maximum, codec.maximum
        selection = (
            statement.with_only_columns(EventRow.id)
            .where(EventRow.id <= codec.maximum)
            .order_by(EventRow.id.desc())
            .limit(tail)
            .subquery()
        )
        minimum, count = session.execute(
            select(func.min(selection.c.id), func.count()).select_from(selection)
        ).one()
        return (int(minimum) - 1 if minimum is not None and count == tail else 0), codec.maximum

    @staticmethod
    def statement(request: EventQuery, allowed: frozenset[str] | None) -> Select[EventRow]:
        """Apply authorization before content filters, including mixed-context protection."""
        statement = select(EventRow)
        mixed = exists(
            select(EventEntityRow.event_id)
            .where(
                EventEntityRow.event_id == EventRow.id, EventEntityRow.entity.not_in(allowed or ())
            )
            .correlate(EventRow)
        )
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
        if request.targets:
            selections = []
            for identity in request.targets:
                specific = TargetQueries.predicate(
                    EventEntityRow.details["target"].as_string(), identity.entity, identity.target
                )
                shared = TargetQueries.predicate(
                    EventRow.details["target"].as_string(), identity.entity, identity.target
                )
                attempt = exists(
                    select(AttemptRow.id)
                    .where(
                        AttemptRow.id == EventRow.attempt_id,
                        TargetQueries.predicate(
                            AttemptRow.target.__clause_element__(), identity.entity, identity.target
                        ),
                        exists(
                            select(AttemptEntityRow.attempt_id).where(
                                AttemptEntityRow.attempt_id == AttemptRow.id,
                                AttemptEntityRow.entity == identity.entity,
                            )
                        ),
                    )
                    .correlate(EventRow)
                )
                shared = or_(shared, attempt)
                if allowed is not None:
                    shared = and_(~mixed, shared)
                selections.append(
                    exists(
                        select(EventEntityRow.event_id).where(
                            EventEntityRow.event_id == EventRow.id,
                            EventEntityRow.entity == identity.entity,
                            or_(specific, shared),
                        )
                    )
                )
            statement = statement.where(or_(*selections))
        for column, values in (
            (EventRow.profile, request.profiles),
            (EventRow.plan, request.plans),
            (EventRow.step, request.steps),
            (EventRow.site, request.sites),
        ):
            if values:
                statement = statement.where(column.in_(values))
                if allowed is not None:
                    statement = statement.where(~mixed)
        if request.operations:
            operation = EventRow.operation.in_(request.operations)
            if allowed is not None:
                operation = and_(~mixed, operation)
                if "event.scoped" in request.operations:
                    operation = or_(operation, mixed)
            statement = statement.where(operation)
        for column, values in (
            (EventRow.category, request.categories),
            (EventRow.outcome, request.outcomes),
        ):
            if values:
                statement = statement.where(column.in_(values))
        for column, value in (
            (EventRow.run_id, request.run_id),
            (EventRow.attempt_id, request.attempt_id),
        ):
            if value is not None:
                statement = statement.where(column == str(value))
        statement = statement.where(
            EventRow.severity.in_(
                [level.value for level in Severity if Severity(request.severity).includes(level)]
            )
        )
        if request.since is not None:
            statement = statement.where(EventRow.occurred_at >= request.since)
        if request.until is not None:
            statement = statement.where(EventRow.occurred_at < request.until)
        return statement

    @staticmethod
    def gap_notices(
        session: Session,
        last: int,
        scanned: int,
        request: EventQuery,
        allowed: frozenset[str] | None,
    ) -> list[EventNotice]:
        """Warn only from deletion evidence visible to the selected entity scope."""
        gaps = session.scalars(
            select(EventGapRow).where(
                EventGapRow.first_id <= scanned,
                EventGapRow.last_id > last,
            )
        )
        for gap in gaps:
            scope = set(gap.entities)
            if allowed is not None and not scope.intersection(allowed):
                continue
            if request.entities and not scope.intersection(request.entities):
                continue
            return [
                EventNotice(
                    code="retention_gap",
                    message="Retained history has gaps in the selected entity scope; deleted events may not match other filters",
                    details={"history_incomplete": True},
                )
            ]
        return []

    @staticmethod
    def recording_notices(
        session: Session,
        rows: list[EventRow],
        request: EventQuery,
        allowed: frozenset[str] | None,
    ) -> list[EventNotice]:
        """Explain missing verbosity only for runs backed by authorized execution evidence."""
        run_ids = {row.run_id for row in rows if row.run_id}
        if request.run_id:
            run_ids.add(str(request.run_id))
        if not run_ids:
            return []
        statement = select(RunRow).where(RunRow.id.in_(run_ids))
        if allowed is not None:
            statement = statement.where(
                exists(
                    select(AttemptRow.id)
                    .join(AttemptEntityRow)
                    .where(
                        AttemptRow.run_id == RunRow.id,
                        AttemptEntityRow.entity.in_(allowed),
                    )
                )
            )
        result = []
        for run in session.scalars(statement):
            if Severity(run.record_level).rank > Severity(request.severity).rank:
                details: JsonObject = {"run_id": run.id, "record_level": run.record_level}
                result.append(
                    EventNotice(
                        code="recording_level",
                        message="Requested detail was not recorded for this run",
                        details=details,
                    )
                )
        return result
