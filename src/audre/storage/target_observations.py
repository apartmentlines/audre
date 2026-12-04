"""Expose shared target reads with scoped, stateless client continuations."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from audre.domain.target_queries import (
    TargetHistoryQuery,
    TargetHistoryResult,
    TargetQuery,
    TargetResult,
)
from audre.storage.cursors import Cursor, CursorCodec
from audre.storage.database import Database
from audre.storage.observation_scope import ObservationScope
from audre.storage.collection_observations import CollectionObservations
from audre.storage.target_queries import TargetQueries


class TargetObservations:
    """Apply client boundaries around the same target queries used by local readers."""

    def __init__(self, database: Database, config_dir: Path | None = None) -> None:
        self.database: Database = database
        self.config_dir: Path | None = config_dir

    def reader(self, entity: str) -> TargetQueries:
        """Recognize configured empty entities without caching configuration across requests."""
        configured = (
            [entity]
            if self.config_dir is not None
            and (self.config_dir / "entities" / f"{entity}.toml").is_file()
            else []
        )
        return TargetQueries(self.database, configured)

    def boundary(
        self,
        session: Session,
        request: TargetQuery | TargetHistoryQuery,
        kind: str,
        allowed: frozenset[str] | None,
        principal: str,
    ) -> Cursor:
        """Bind continuations to installation, selection, account and current grants."""
        scope = ObservationScope(self.database, allowed, principal)
        scope.require([request.entity])
        return scope.boundary(session, request, kind, request.cursor)

    @staticmethod
    def continuation(cursor: Cursor, position: str | None) -> str | None:
        """Wrap a shared reader's keyset position without changing its ordering."""
        if position is None:
            return None
        return CursorCodec.encode(cursor.model_copy(update={"position": position}))

    def targets(
        self,
        request: TargetQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> TargetResult:
        """Search current names and identifiers or return one exact, alias-aware selection."""
        with self.database.read() as session:
            cursor = self.boundary(session, request, "targets", allowed_entities, principal)
            reader = self.reader(request.entity)
            reader.require_entity(session, request.entity)
            if request.target is not None:
                result = TargetResult(
                    targets=[reader.detail_in(session, request.entity, request.target)],
                    next_cursor=None,
                )
            else:
                page = reader.choices(
                    session,
                    request.entity,
                    search=request.search,
                    after=cursor.position,
                    limit=request.page_size,
                )
                result = TargetResult(
                    targets=reader.details(session, request.entity, page.targets),
                    next_cursor=self.continuation(cursor, page.next_after),
                )
            if request.include_summary:
                collection = CollectionObservations(self.database, self.config_dir)
                result.collection_summaries = [
                    collection.summary(session, info.entity, info.target) for info in result.targets
                ]
            return ObservationScope.bounded(result, request.max_response_bytes)

    def history(
        self,
        request: TargetHistoryQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> TargetHistoryResult:
        """Keep later publications out of an in-progress history sweep, including backfills."""
        with self.database.read() as session:
            cursor = self.boundary(session, request, "target_history", allowed_entities, principal)
            reader = self.reader(request.entity)
            info = reader.detail_in(session, request.entity, request.target)
            page = reader.history(
                session,
                info,
                before=cursor.position,
                limit=request.page_size,
                since=request.since,
                until=request.until,
                horizon=cursor.horizon,
            )
            return TargetHistoryResult(
                entity=info.entity,
                target=info.target,
                site=info.site,
                observations=page.observations,
                snapshot_publication=cursor.horizon,
                next_cursor=self.continuation(cursor, page.next_before),
            )
