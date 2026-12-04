"""Aggregate current collected records within one coherent, read-only snapshot."""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Select, case, func
from sqlalchemy.orm import Session

from audre.analytics.buckets import CalendarBuckets
from audre.analytics.aggregation import SourceAggregation
from audre.analytics.contracts import AnalyticsRequest
from audre.analytics.freshness import FreshnessQueries
from audre.analytics.results import AnalyticsDashboard, AnalyticsView, TimeBucket
from audre.analytics.classification import Classification, ClassificationService
from audre.domain.contracts import Entity, StoredRecord
from audre.presentation.contracts import SchemaContext
from audre.presentation.registry import PresentationRegistry
from audre.storage.browse import BrowseQueries
from audre.storage.database import Database
from audre.storage.tables import RecordRow


class AnalyticsService:
    """Own no sessions or content cache; perform common counts and grouping in SQL."""

    def __init__(
        self,
        database: Database,
        entities: Mapping[str, Entity] | None = None,
        registry: PresentationRegistry | None = None,
    ) -> None:
        self.database: Database = database
        self.registry: PresentationRegistry = (
            registry if registry is not None else PresentationRegistry.builtins()
        )
        self.browse: BrowseQueries = BrowseQueries(database, entities, self.classify)

    def classify(self, record: StoredRecord, schema: SchemaContext) -> Classification:
        """Reuse independently selected source classification for the compact header."""
        entity = self.browse.catalog.entities.get(record.entity)
        return ClassificationService(self.registry).classify(
            record, schema, entity.presentation if entity else None
        )

    def query(
        self, request: AnalyticsRequest, *, feed_cursor: str | None = None
    ) -> AnalyticsDashboard:
        """Return a complete dashboard boundary with bounded time and feed series."""
        with self.database.read() as session:
            return self.dashboard(session, request, feed_cursor=feed_cursor)

    def view(
        self,
        request: AnalyticsRequest,
        *,
        feed_cursor: str | None = None,
        target_after: str | None = None,
        target_search: str = "",
    ) -> AnalyticsView:
        """Read page metadata alongside aggregates without a second inconsistent snapshot."""
        with self.database.read() as session:
            dashboard = self.dashboard(session, request, feed_cursor=feed_cursor)
            return AnalyticsView(
                dashboard=dashboard,
                summary=self.browse.catalog.summary(
                    session, request.entity, request.target, dashboard.watermark
                ),
                tabs=self.browse.catalog.tabs(session),
                targets=self.browse.catalog.targets(
                    session,
                    request.entity,
                    after=target_after,
                    search=target_search,
                    selected=request.target,
                ),
            )

    def dashboard(
        self,
        session: Session,
        request: AnalyticsRequest,
        *,
        feed_cursor: str | None = None,
    ) -> AnalyticsDashboard:
        """Compose generic, source-derived and freshness evidence in a caller-owned snapshot."""
        if request.entity is not None:
            self.browse.catalog.require_entity(session, request.entity)
        watermark = self.browse.catalog.watermark(session, request.entity)
        result = self.generic(session, request, watermark)
        SourceAggregation(self.registry, self.browse.catalog.entities).apply(session, result)
        result.latest_publication = FreshnessQueries.latest(session, request)
        result.feeds, result.next_feed_cursor = FreshnessQueries.feeds(
            session, request, watermark, self.database.cursor_identity(), feed_cursor
        )
        return result

    def generic(
        self, session: Session, request: AnalyticsRequest, watermark: int
    ) -> AnalyticsDashboard:
        """Count current identities once, with source dates distinct from the selected time axis."""
        selection = request
        scope = self.browse.matches(selection)
        timestamp = self.browse.timestamp(selection)
        count, source_dated, source_first, source_last, dated, first, last = session.execute(
            scope.with_only_columns(
                func.count(RecordRow.id),
                func.count(RecordRow.source_posted_at),
                func.min(RecordRow.source_posted_at),
                func.max(RecordRow.source_posted_at),
                func.count(timestamp),
                func.min(timestamp),
                func.max(timestamp),
            )
        ).one()
        buckets = CalendarBuckets(request, first, last)
        series = buckets.build()
        self.count_series(session, scope, request, series)
        notices = [
            "Counts describe collected records; zero buckets do not prove no source activity or continuous collection."
        ]
        if request.time_field == "source_posted" and (
            request.since is not None or request.until is not None
        ):
            notices.append("Records with unknown source dates are excluded by the date bounds.")
        if not series:
            notices.append(
                "No known dates in this selection; choose both date bounds to display an empty interval."
            )
        return AnalyticsDashboard(
            request=request,
            watermark=watermark,
            records=count,
            source_start=source_first,
            source_end=source_last,
            unknown_source_dates=count - source_dated,
            unknown_selected_dates=count - dated,
            bucket=buckets.size,
            series=series,
            notices=notices,
        )

    def count_series(
        self,
        session: Session,
        scope: Select[RecordRow],
        request: AnalyticsRequest,
        series: list[TimeBucket],
    ) -> None:
        """Use one bounded SQL grouping query without loading any record payloads."""
        if not series:
            return
        timestamp = self.browse.timestamp(request)
        group = case(
            *[
                ((timestamp >= bucket.start) & (timestamp < bucket.end), index)
                for index, bucket in enumerate(series)
            ],
            else_=-1,
        ).label("bucket")
        rows = session.execute(
            scope.with_only_columns(group, func.count(RecordRow.id)).group_by(group)
        )
        for index, count in rows:
            if index >= 0:
                series[index].records = count
