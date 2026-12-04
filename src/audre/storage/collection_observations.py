"""Read authorized inventories and compact collection evidence using shared local queries."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from audre.analytics.contracts import AnalyticsRequest
from audre.analytics.freshness import FreshnessQueries
from audre.config.entities import EntityLoader
from audre.domain.collection_views import CollectionSummary
from audre.domain.entity_queries import EntityInfo, EntityQuery, EntityResult
from audre.domain.errors import ConfigurationError
from audre.storage.cursors import CursorCodec
from audre.storage.data import DataService
from audre.storage.database import Database
from audre.storage.observation_scope import ObservationScope
from audre.storage.tables import EntityRow, RecordRow


class CollectionObservations:
    """Discover names before loading selected definitions or aggregating selected records."""

    def __init__(self, database: Database, config_dir: Path | None = None) -> None:
        self.database: Database = database
        self.config_dir: Path | None = config_dir

    def names(self, session: Session, allowed: frozenset[str] | None) -> tuple[set[str], set[str]]:
        """Filter configured and stored names before inspecting any entity contents."""
        configured = (
            {path.stem for path in (self.config_dir / "entities").glob("*.toml")}
            if self.config_dir
            else set()
        )
        statement = select(EntityRow.name)
        if allowed is not None:
            statement = statement.where(EntityRow.name.in_(allowed))
            configured &= allowed
        return configured, set(session.scalars(statement))

    def summary(self, session: Session, entity: str, target: str | None) -> CollectionSummary:
        """Measure an already authorized selection in the caller's consistent snapshot."""
        result = DataService(self.database).measure(session, entity, target)
        result.latest_publication = FreshnessQueries.latest(
            session, AnalyticsRequest(entity=entity, target=target)
        )
        return result

    def entities(
        self,
        request: EntityQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> EntityResult:
        """Return bounded inventory or exact inspection, with expensive counts opt-in."""
        scope = ObservationScope(self.database, allowed_entities, principal)
        scope.require([request.entity] if request.entity else [])
        with self.database.read() as session:
            cursor = scope.boundary(session, request, "entities", request.cursor)
            configured, stored = self.names(session, allowed_entities)
            names = sorted(configured | stored)
            if request.entity is not None:
                if request.entity not in names:
                    raise ConfigurationError("Entity not found")
                names = [request.entity]
            names = [name for name in names if cursor.position is None or name > cursor.position]
            more = len(names) > request.page_size
            selected = names[: request.page_size]
            values: list[EntityInfo] = []
            for name in selected:
                display_name = (
                    EntityLoader(self.config_dir).load(name).display_name
                    if name in configured and self.config_dir
                    else name
                )
                count = (
                    session.scalar(select(func.count(RecordRow.id)).where(RecordRow.entity == name))
                    or 0
                )
                values.append(
                    EntityInfo(
                        entity=name,
                        display_name=display_name,
                        configured=name in configured,
                        stored=name in stored,
                        records=count,
                        collection=(
                            self.summary(session, name, None) if request.include_summary else None
                        ),
                    )
                )
            following = (
                CursorCodec.encode(cursor.model_copy(update={"position": selected[-1]}))
                if more
                else None
            )
            return scope.bounded(
                EntityResult(entities=values, next_cursor=following), request.max_response_bytes
            )
