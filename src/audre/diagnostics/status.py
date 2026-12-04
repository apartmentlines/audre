"""Page current execution states without unbounded embedded attempts or publications."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from pydantic import AwareDatetime, ValidationError
from sqlalchemy import and_, or_

from audre.diagnostics.queries import DiagnosticQueries
from audre.domain.contracts import Contract
from audre.domain.errors import ConfigurationError
from audre.domain.event_queries import StatusPage, StatusPageQuery, StatusQuery
from audre.storage.cursors import CursorCodec
from audre.storage.database import Database
from audre.storage.observation_scope import ObservationScope
from audre.storage.tables import AttemptRow, RunRow


class StatusPosition(Contract):
    """Keep a run-start boundary and optional run/attempt keyset inside the scoped cursor."""

    boundary: AwareDatetime
    run_started: AwareDatetime
    run_id: str
    attempt_started: AwareDatetime | None = None
    attempt_id: str | None = None


class StatusObservations:
    """Reuse status projection while limiting each independent level of execution history."""

    def __init__(self, database: Database, state_dir: Path | None = None) -> None:
        self.database: Database = database
        self.queries: DiagnosticQueries = DiagnosticQueries(database, state_dir)

    def query(
        self,
        request: StatusPageQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> StatusPage:
        """Drain runs and each run's attempts independently with fresh authorization."""
        scope = ObservationScope(self.database, allowed_entities, principal)
        scope.require(request.entities + [item.entity for item in request.targets])
        controls = {
            "cursor",
            "attempt_cursor",
            "page_size",
            "attempt_page_size",
            "max_response_bytes",
        }
        selection = StatusQuery.model_validate(request.model_dump(exclude=controls - {"page_size"}))
        allowed = allowed_entities
        if allowed is not None and request.entities:
            allowed &= frozenset(request.entities)
        with self.database.read() as session:
            cursor = scope.boundary(
                session,
                request,
                "status_attempts" if request.attempt_cursor else "status_runs",
                request.attempt_cursor or request.cursor,
                controls=controls,
            )
            position = None
            if request.cursor or request.attempt_cursor:
                try:
                    position = StatusPosition.model_validate_json(cursor.position or "")
                except ValidationError as exc:
                    raise ConfigurationError("Invalid status cursor; restart the query") from exc
            boundary = position.boundary if position else datetime.now(UTC)
            attempts = self.queries.attempts(selection, allowed).where(
                AttemptRow.started_at <= boundary
            )
            runs = self.queries.runs(selection, allowed, attempts).where(
                RunRow.started_at <= boundary
            )
            after = None
            if position is not None:
                if request.attempt_cursor:
                    if position.attempt_started is None or position.attempt_id is None:
                        raise ConfigurationError("Invalid attempt cursor")
                    runs = runs.where(RunRow.id == position.run_id)
                    after = (position.attempt_started, position.attempt_id)
                else:
                    runs = runs.where(
                        or_(
                            RunRow.started_at < position.run_started,
                            and_(
                                RunRow.started_at == position.run_started,
                                RunRow.id > position.run_id,
                            ),
                        )
                    )
            rows = list(
                session.scalars(
                    runs.order_by(RunRow.started_at.desc(), RunRow.id).limit(request.page_size + 1)
                )
            )
            more = len(rows) > request.page_size
            values = []
            for row in rows[: request.page_size]:
                result = self.queries.run(
                    session,
                    row,
                    selection,
                    allowed,
                    attempts,
                    attempt_limit=request.attempt_page_size,
                    attempt_after=after,
                )
                more_attempts = result.pop("has_more_attempts")
                result["next_attempt_cursor"] = None
                if more_attempts:
                    summaries = result["attempts"]
                    assert isinstance(summaries, list) and isinstance(summaries[-1], dict)
                    last = summaries[-1]
                    point = StatusPosition(
                        boundary=boundary,
                        run_started=row.started_at,
                        run_id=row.id,
                        attempt_started=datetime.fromisoformat(str(last["started_at"])),
                        attempt_id=str(last["id"]),
                    )
                    result["next_attempt_cursor"] = CursorCodec.encode(
                        cursor.model_copy(
                            update={"kind": "status_attempts", "position": point.model_dump_json()}
                        )
                    )
                values.append(result)
            following = None
            if more:
                row = rows[request.page_size - 1]
                point = StatusPosition(boundary=boundary, run_started=row.started_at, run_id=row.id)
                following = CursorCodec.encode(
                    cursor.model_copy(update={"position": point.model_dump_json()})
                )
            notices = (
                [
                    "Target filters omit attempts without stored target attribution or full entity access."
                ]
                if request.targets
                else []
            )
            return scope.bounded(
                StatusPage(runs=values, next_cursor=following, notices=notices),
                request.max_response_bytes,
            )
