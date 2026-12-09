"""Share bounded event reads and current, entity-scoped execution summaries."""

from __future__ import annotations

from pathlib import Path
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, and_, exists, func, or_, select
from sqlalchemy.orm import Session

from audre.diagnostics.reader import EventReader
from audre.diagnostics.stream import EventStream
from audre.domain.contracts import JsonObject
from audre.domain.errors import ConfigurationError
from audre.domain.event_queries import EventBatch, EventQuery, StatusQuery
from audre.storage.database import Database
from audre.storage.target_queries import TargetQueries
from audre.storage.tables import AttemptEntityRow, AttemptRow, EventRow, PublicationRow, RunRow


class DiagnosticQueries:
    """Keep all event consumers on one reader and status independent of event recording."""

    def __init__(self, database: Database, state_dir: Path | None = None) -> None:
        self.database: Database = database
        self.reader: EventReader = EventReader(database, state_dir)

    def events(
        self,
        request: EventQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> EventBatch:
        """Return one bounded historical page without connecting to notifications."""
        return self.reader.events(request, allowed_entities=allowed_entities, principal=principal)

    @staticmethod
    def attempts(request: StatusQuery, allowed: frozenset[str] | None) -> Select[AttemptRow]:
        """Select current attempts before summarization, without probing hidden metadata."""
        statement = select(AttemptRow)
        scopes = select(AttemptEntityRow.attempt_id).where(
            AttemptEntityRow.attempt_id == AttemptRow.id
        )
        if allowed is not None:
            statement = statement.where(exists(scopes.where(AttemptEntityRow.entity.in_(allowed))))
            if request.plans or request.profiles or request.outcomes or request.targets:
                statement = statement.where(
                    ~exists(scopes.where(AttemptEntityRow.entity.not_in(allowed)))
                )
        if request.entities:
            statement = statement.where(
                exists(scopes.where(AttemptEntityRow.entity.in_(request.entities)))
            )
        if request.targets:
            statement = statement.where(
                or_(
                    *(
                        and_(
                            exists(scopes.where(AttemptEntityRow.entity == identity.entity)),
                            TargetQueries.predicate(
                                AttemptRow.target.__clause_element__(),
                                identity.entity,
                                identity.target,
                            ),
                        )
                        for identity in request.targets
                    )
                )
            )
        if request.attempt_id is not None:
            statement = statement.where(AttemptRow.id == str(request.attempt_id))
        if request.plans:
            statement = statement.where(AttemptRow.plan.in_(request.plans))
        if request.outcomes:
            statement = statement.where(AttemptRow.outcome.in_(request.outcomes))
        if request.sites:
            evidence = EventReader.statement(
                EventQuery(entities=request.entities, sites=request.sites, severity="debug"),
                allowed,
            )
            statement = statement.where(
                AttemptRow.id.in_(evidence.with_only_columns(EventRow.attempt_id))
            )
        return statement

    def status(
        self, request: StatusQuery, *, allowed_entities: frozenset[str] | None = None
    ) -> list[JsonObject]:
        """Read current states even when events are suppressed; time bounds select run start."""
        request = StatusQuery.model_validate(request.model_dump())
        if (
            allowed_entities is not None
            and (set(request.entities) | {item.entity for item in request.targets})
            - allowed_entities
        ):
            raise ConfigurationError("Entity access denied")
        allowed = allowed_entities
        if allowed is not None and request.entities:
            allowed &= frozenset(request.entities)
        attempts = self.attempts(request, allowed)
        runs = self.runs(request, allowed, attempts)
        with self.database.read() as session:
            return [
                self.run(session, row, request, allowed, attempts)
                for row in session.scalars(
                    runs.order_by(RunRow.started_at.desc(), RunRow.id).limit(request.page_size)
                )
            ]

    @staticmethod
    def runs(
        request: StatusQuery, allowed: frozenset[str] | None, attempts: Select[AttemptRow]
    ) -> Select[RunRow]:
        """Select runs only through visible attempts when an execution scope is supplied."""
        runs = select(RunRow)
        if request.run_id is not None:
            runs = runs.where(RunRow.id == str(request.run_id))
        if request.profiles:
            runs = runs.where(RunRow.profile.in_(request.profiles))
        if request.since is not None:
            runs = runs.where(RunRow.started_at >= request.since)
        if request.until is not None:
            runs = runs.where(RunRow.started_at < request.until)
        scoped = allowed is not None or bool(
            request.entities
            or request.targets
            or request.plans
            or request.sites
            or request.attempt_id
        )
        matching = RunRow.id.in_(attempts.with_only_columns(AttemptRow.run_id))
        if scoped:
            runs = runs.where(matching)
        elif request.outcomes:
            runs = runs.where(or_(matching, RunRow.outcome.in_(request.outcomes)))
        return runs

    def run(
        self,
        session: Session,
        run: RunRow,
        request: StatusQuery,
        allowed: frozenset[str] | None,
        attempts: Select[AttemptRow],
        *,
        attempt_limit: int | None = None,
        attempt_after: tuple[datetime, str] | None = None,
    ) -> JsonObject:
        """Aggregate retained evidence in SQL, with no unbounded event list in memory."""
        evidence_request = EventQuery(
            run_id=UUID(run.id),
            attempt_id=request.attempt_id,
            entities=request.entities,
            targets=request.targets,
            plans=request.plans,
            sites=request.sites,
            severity="debug",
        )
        evidence = EventReader.statement(evidence_request, allowed)
        if request.outcomes:
            evidence = evidence.where(
                EventRow.attempt_id.in_(attempts.with_only_columns(AttemptRow.id))
            )
        counts = dict(
            session.execute(
                evidence.with_only_columns(EventRow.severity, func.count()).group_by(
                    EventRow.severity
                )
            ).all()
        )
        selected_attempts = attempts.where(AttemptRow.run_id == run.id)
        attempt_count = (
            session.scalar(select(func.count()).select_from(selected_attempts.subquery())) or 0
        )
        if attempt_after is not None:
            at, identifier = attempt_after
            selected_attempts = selected_attempts.where(
                or_(
                    AttemptRow.started_at > at,
                    and_(AttemptRow.started_at == at, AttemptRow.id > identifier),
                )
            )
        selected_attempts = selected_attempts.order_by(AttemptRow.started_at, AttemptRow.id)
        if attempt_limit is not None:
            selected_attempts = selected_attempts.limit(attempt_limit + 1)
        rows = list(session.scalars(selected_attempts))
        more = attempt_limit is not None and len(rows) > attempt_limit
        if attempt_limit is not None:
            rows = rows[:attempt_limit]
        summaries = [
            self.attempt(
                session,
                row,
                request,
                allowed,
                publication_limit=200 if attempt_limit is not None else None,
            )
            for row in rows
        ]
        notices = self.reader.recording_notices(session, [], evidence_request, allowed)
        notices.extend(
            self.reader.gap_notices(
                session, 0, EventStream.state(session).high_water, evidence_request, allowed
            )
        )
        result: JsonObject = {
            "id": run.id,
            "profile": run.profile,
            "started_at": run.started_at.isoformat(),
            "finished_at": (
                run.finished_at.isoformat() if run.finished_at and allowed is None else None
            ),
            "outcome": run.outcome if allowed is None else "scoped",
            "attempts": [item for item in summaries],
            "attempt_count": attempt_count,
            "warning_count": counts.get("warning", 0),
            "error_count": counts.get("error", 0),
            "notices": [notice.model_dump(mode="json") for notice in notices],
        }
        if attempt_limit is not None:
            result["has_more_attempts"] = more
        if request.run_id or request.attempt_id:
            result.update(self.recorded_activity(session, evidence, allowed))
        return result

    def attempt(
        self,
        session: Session,
        row: AttemptRow,
        request: StatusQuery,
        allowed: frozenset[str] | None,
        *,
        publication_limit: int | None = None,
    ) -> JsonObject:
        """Report current scoped state, never substitute a historical outcome for it."""
        entities = set(
            session.scalars(
                select(AttemptEntityRow.entity).where(AttemptEntityRow.attempt_id == row.id)
            )
        )
        visible = entities if allowed is None else entities & allowed
        if request.entities:
            visible &= set(request.entities)
        partial = allowed is not None and not entities <= allowed
        evidence = EventReader.statement(
            EventQuery(
                attempt_id=UUID(row.id),
                entities=request.entities,
                targets=request.targets,
                sites=request.sites,
                severity="debug",
            ),
            allowed,
        )
        retries = session.scalar(evidence.with_only_columns(func.max(EventRow.retry_number))) or 0
        latest = session.scalar(evidence.order_by(EventRow.id.desc()).limit(1))
        result: JsonObject = {
            "id": row.id,
            "parent_attempt_id": None if partial else row.parent_attempt_id,
            "target": None if partial else row.target,
            "target_count": None if partial else row.target_count,
            "plan": None if partial else row.plan,
            "entities": [name for name in sorted(visible)],
            "outcome": "unknown" if partial else row.outcome,
            "started_at": row.started_at.isoformat(),
            "finished_at": row.finished_at.isoformat() if row.finished_at and not partial else None,
            "retry_count": retries,
            "next_retry_at": (
                latest.next_retry_at.isoformat()
                if latest and latest.next_retry_at and row.outcome == "retrying" and not partial
                else None
            ),
        }
        if not partial:
            publication_scope = select(PublicationRow).where(
                or_(
                    PublicationRow.attempt_id == row.id,
                    PublicationRow.parent_attempt_id == row.id,
                )
            )
            counts = session.execute(
                publication_scope.with_only_columns(
                    func.count(PublicationRow.id),
                    func.coalesce(func.sum(PublicationRow.inserted), 0),
                    func.coalesce(func.sum(PublicationRow.updated), 0),
                    func.coalesce(func.sum(PublicationRow.unchanged), 0),
                    func.coalesce(func.sum(PublicationRow.skipped), 0),
                )
            ).one()
            result["publication_counts"] = dict(
                zip(("publications", "inserted", "updated", "unchanged", "skipped"), counts)
            )
            identifiers = publication_scope.with_only_columns(PublicationRow.id).order_by(
                PublicationRow.id
            )
            if publication_limit is not None:
                identifiers = identifiers.limit(publication_limit)
                result["publication_ids_truncated"] = counts[0] > publication_limit
            result["publication_ids"] = list(session.scalars(identifiers))
        if request.run_id or request.attempt_id:
            result.update(self.recorded_activity(session, evidence, allowed))
        return result

    def recorded_activity(
        self, session: Session, evidence: Select[EventRow], allowed: frozenset[str] | None
    ) -> JsonObject:
        """Expose bounded projected evidence without treating historical events as current state."""
        result: JsonObject = {}
        for name, statement in (
            ("latest_event", evidence),
            ("latest_activity", evidence.where(EventRow.severity != "debug")),
            ("latest_error", evidence.where(EventRow.severity == "error")),
        ):
            row = session.scalar(statement.order_by(EventRow.id.desc()).limit(1))
            if row is None:
                result[name] = None
                continue
            projected = self.reader.projection.event(session, row, allowed)
            activity: JsonObject = {
                key: projected[key]
                for key in (
                    "id",
                    "occurred_at",
                    "operation",
                    "message",
                    "severity",
                    "category",
                    "site",
                    "step",
                )
            }
            if name == "latest_activity":
                activity["details"] = projected["details"]
            result[name] = activity
        return result
