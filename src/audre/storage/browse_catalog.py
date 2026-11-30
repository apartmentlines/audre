"""Read entity discovery, target choices, publication boundaries and compact summaries."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from threading import Lock

from sqlalchemy import Select, func, select, true, union
from sqlalchemy.orm import Session

from audre.analytics.classification import Classification
from audre.domain.browse import BrowseError, EntitySummary, EntityTab, TargetPage
from audre.domain.contracts import Entity, StoredRecord
from audre.presentation.contracts import SchemaContext
from audre.storage.materialization import RecordMaterializer
from audre.storage.tables import (
    EntityRow,
    FeedTrackingRow,
    PublicationRow,
    RecordObservationRow,
    RecordRow,
)

type Classifier = Callable[[StoredRecord, SchemaContext], Classification]


class BrowseCatalog:
    """Use caller-owned read snapshots and injected source classification only."""

    BATCH_SIZE = 300
    CACHE_SIZE = 64

    def __init__(
        self, entities: Mapping[str, Entity], classifier: Classifier | None = None
    ) -> None:
        self.entities = {name: entity.model_copy(deep=True) for name, entity in entities.items()}
        self.classifier = classifier
        self._summaries: OrderedDict[
            tuple[object, str | None, str | None, int, int, int], EntitySummary
        ] = OrderedDict()
        self._lock = Lock()

    def tabs(self, session: Session) -> list[EntityTab]:
        """Discover empty configured and stored-only namespaces without creating either."""
        names = set(session.scalars(select(EntityRow.name))) | set(self.entities)
        tabs = [
            EntityTab(
                name=name,
                display_name=self.entities[name].display_name if name in self.entities else name,
                configured=name in self.entities,
            )
            for name in names
        ]
        return sorted(tabs, key=lambda tab: (tab.display_name.casefold(), tab.name))

    def require_entity(self, session: Session, name: str) -> None:
        """Distinguish absent namespaces from configured empty entities."""
        if name not in self.entities and session.get(EntityRow, name) is None:
            raise BrowseError("Entity not found.", "missing")

    @staticmethod
    def records(entity: str | None, target: str | None) -> Select[RecordRow]:
        """Build a shared all-time scope without applying browse date filters."""
        statement = select(RecordRow)
        if entity is not None:
            statement = statement.where(RecordRow.entity == entity)
        return statement.where(RecordRow.target == target) if target is not None else statement

    @staticmethod
    def watermark(session: Session, entity: str | None) -> int:
        """Include all entity observations and latest empty-feed publication evidence."""
        records = (
            session.scalar(
                select(func.max(RecordObservationRow.publication_id))
                .join(RecordRow, RecordRow.id == RecordObservationRow.record_id)
                .where(true() if entity is None else RecordRow.entity == entity)
            )
            or 0
        )
        feeds = (
            session.scalar(
                select(func.max(FeedTrackingRow.publication_id)).where(
                    true() if entity is None else FeedTrackingRow.entity == entity
                )
            )
            or 0
        )
        return max(records, feeds)

    @staticmethod
    def targets(
        session: Session,
        entity: str | None,
        *,
        after: str | None = None,
        search: str = "",
        limit: int = 100,
    ) -> TargetPage:
        """Page exact canonical targets including verified feeds with no stored records."""
        if not 1 <= limit <= 200 or len(search) > 4096 or (after is not None and len(after) > 4096):
            raise BrowseError("Invalid target selection; reset target search.")
        targets = union(
            select(RecordRow.target).where(
                true() if entity is None else RecordRow.entity == entity
            ),
            select(FeedTrackingRow.target).where(
                true() if entity is None else FeedTrackingRow.entity == entity
            ),
        ).subquery()
        statement = select(targets.c.target).order_by(targets.c.target).limit(limit + 1)
        if after is not None:
            statement = statement.where(targets.c.target > after)
        if search:
            statement = statement.where(targets.c.target.contains(search, autoescape=True))
        values = list(session.scalars(statement))
        return TargetPage(
            targets=values[:limit], next_after=values[limit - 1] if len(values) > limit else None
        )

    def summary(
        self, session: Session, entity: str | None, target: str | None, watermark: int
    ) -> EntitySummary:
        """Reuse summaries only while publication and scope sizes remain unchanged."""
        records = (
            session.scalar(self.records(entity, target).with_only_columns(func.count(RecordRow.id)))
            or 0
        )
        feeds = select(func.count()).select_from(FeedTrackingRow)
        if entity is not None:
            feeds = feeds.where(FeedTrackingRow.entity == entity)
        if target is not None:
            feeds = feeds.where(FeedTrackingRow.target == target)
        feed_count = session.scalar(feeds) or 0
        key = session.get_bind().engine, entity, target, watermark, records, feed_count
        with self._lock:
            cached = self._summaries.get(key)
            if cached is not None:
                self._summaries.move_to_end(key)
                return cached.model_copy(deep=True)
        result = self._summary(session, entity, target, watermark)
        with self._lock:
            self._summaries[key] = result.model_copy(deep=True)
            while len(self._summaries) > self.CACHE_SIZE:
                self._summaries.popitem(last=False)
        return result

    def _summary(
        self, session: Session, entity: str | None, target: str | None, watermark: int
    ) -> EntitySummary:
        """Aggregate metadata in SQL and classify records in bounded batches."""
        scope = self.records(entity, target)
        count, dated, source_start, source_end = session.execute(
            scope.with_only_columns(
                func.count(RecordRow.id),
                func.count(RecordRow.source_posted_at),
                func.min(RecordRow.source_posted_at),
                func.max(RecordRow.source_posted_at),
            )
        ).one()
        observation_ids = (
            select(RecordObservationRow.publication_id)
            .join(RecordRow, RecordRow.id == RecordObservationRow.record_id)
            .where(true() if entity is None else RecordRow.entity == entity)
        )
        feeds = select(FeedTrackingRow).where(
            true() if entity is None else FeedTrackingRow.entity == entity
        )
        if target is not None:
            observation_ids = observation_ids.where(RecordRow.target == target)
            feeds = feeds.where(FeedTrackingRow.target == target)
        feed_ids = feeds.with_only_columns(FeedTrackingRow.publication_id)
        evidence_ids = union(observation_ids, feed_ids)
        first, last = session.execute(
            select(
                func.min(PublicationRow.published_at), func.max(PublicationRow.published_at)
            ).where(PublicationRow.id.in_(evidence_ids))
        ).one()
        feed_boundary = session.scalar(
            feeds.with_only_columns(func.max(FeedTrackingRow.last_completed_run))
        )
        result = EntitySummary(
            entity=entity,
            target=target,
            watermark=watermark,
            records=count,
            source_start=source_start,
            source_end=source_end,
            unknown_source_dates=count - dated,
            first_observed=first if count else None,
            last_observed=last,
            feed_only=count == 0 and last is not None,
            latest_feed_boundary=feed_boundary,
        )
        self._classify(session, scope, result)
        return result

    def _classify(self, session: Session, scope: Select[RecordRow], result: EntitySummary) -> None:
        """Never claim a complete split when a provider fails for any scanned record."""
        if self.classifier is None:
            result.unclassified = result.records
            return
        counts = {"post": 0, "comment": 0, "reply": 0, "record": 0}
        last_id = 0
        while True:
            rows = list(
                session.scalars(
                    scope.where(RecordRow.id > last_id)
                    .order_by(RecordRow.id)
                    .limit(self.BATCH_SIZE)
                )
            )
            if not rows:
                break
            contexts = [
                SchemaContext.from_snapshot(value)
                for value in RecordMaterializer.schemas(session, rows)
            ]
            schemas = {(value.entity, value.schema_version): value for value in contexts}
            for record in RecordMaterializer.records(session, rows):
                value = self.classifier(record, schemas[(record.entity, record.schema_version)])
                if value.unavailable:
                    result.notices.append(
                        "Post/comment counts unavailable; source classification failed."
                    )
                    return
                counts[value.kind] += 1
            last_id = rows[-1].id
        result.posts = counts["post"]
        result.comments = counts["comment"] + counts["reply"]
        result.unclassified = counts["record"]
