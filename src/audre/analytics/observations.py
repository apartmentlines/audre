"""Authorize bounded analytics over one entity before invoking shared aggregation."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field

from audre.analytics.contracts import AnalyticsRequest, AnalyticsWindow
from audre.analytics.results import AnalyticsDashboard
from audre.analytics.service import AnalyticsService
from audre.config.entities import EntityLoader
from audre.domain.contracts import Name
from audre.storage.cursors import CursorCodec
from audre.storage.database import Database
from audre.storage.observation_scope import ObservationScope
from audre.storage.target_queries import TargetQueries


class AnalyticsQuery(AnalyticsWindow):
    """Select a permitted entity and optional target for current-data analytics."""

    entity: Name = Field(
        description="Required entity from entities; aggregations never cross namespaces."
    )
    feed_cursor: str | None = Field(
        default=None,
        description="Previous next_feed_cursor with unchanged selection; restart if data or permissions changed. Aggregates are repeated while feed coverage advances.",
    )
    max_response_bytes: int = Field(default=4_000_000, ge=1024, le=32_000_000)

    def analytics_request(self) -> AnalyticsRequest:
        """Keep remote pagination and response controls out of the shared analytic selection."""
        return AnalyticsRequest.model_validate(
            self.model_dump(exclude={"feed_cursor", "max_response_bytes"})
        )


class AnalyticsObservations:
    """Reapply grants on every request and protect shared feed continuation tokens."""

    def __init__(self, database: Database, config_dir: Path) -> None:
        self.database: Database = database
        self.config_dir: Path = config_dir

    def query(
        self,
        request: AnalyticsQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> AnalyticsDashboard:
        """Use the same classification, discussion statistics and freshness as local analytics."""
        scope = ObservationScope(self.database, allowed_entities, principal)
        scope.require([request.entity])
        entities = {}
        if (self.config_dir / "entities" / f"{request.entity}.toml").is_file():
            entities[request.entity] = EntityLoader(self.config_dir).load(request.entity)
        service = AnalyticsService(self.database, entities)
        with self.database.read() as session:
            boundary = scope.boundary(
                session,
                request,
                "analytics",
                request.feed_cursor,
                controls={"feed_cursor", "max_response_bytes"},
            )
            selection = request.analytics_request()
            if request.target is not None:
                selection.target = (
                    TargetQueries(self.database, entities)
                    .detail_in(session, request.entity, request.target)
                    .target
                )
            result = service.dashboard(session, selection, feed_cursor=boundary.position)
            if result.next_feed_cursor is not None:
                result.next_feed_cursor = CursorCodec.encode(
                    boundary.model_copy(update={"position": result.next_feed_cursor})
                )
            return scope.bounded(result, request.max_response_bytes)
