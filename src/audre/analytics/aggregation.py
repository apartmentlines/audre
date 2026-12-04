"""Accumulate schema-aware discussion evidence in bounded payload batches."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping
from datetime import datetime

from sqlalchemy.orm import Session

from audre.analytics.classification import ClassificationService
from audre.analytics.contracts import AggregationContext, AnalyticsRecord
from audre.analytics.providers import ProviderAggregation
from audre.analytics.relationships import DiscussionRoots
from audre.analytics.results import AnalyticsDashboard, DiscussionSummary, DistributionBucket
from audre.domain.browse import BrowseError
from audre.domain.contracts import Entity, StoredRecord
from audre.presentation.contracts import RecordKind, SchemaContext
from audre.presentation.registry import PresentationRegistry
from audre.storage.browse_catalog import BrowseCatalog
from audre.storage.materialization import RecordMaterializer
from audre.storage.tables import RecordRow


class SourceAggregation:
    """Retain numeric per-root counts, never whole-entity content or ancestor objects.

    Exact cohort statistics inspect all current records in the selected entity/target
    because descendants and known parent posts can lie outside the selected dates.
    Payloads, schemas and provenance are read in batches of at most 300. Relationship
    lookups operate on a batch of comment IDs, not one query per comment.
    """

    BATCH_SIZE: int = 300

    def __init__(self, registry: PresentationRegistry, entities: Mapping[str, Entity]) -> None:
        self.registry: PresentationRegistry = registry
        self.entities: Mapping[str, Entity] = entities
        self.classifier: ClassificationService = ClassificationService(registry)

    def apply(self, session: Session, result: AnalyticsDashboard) -> None:
        """Expose complete derived measures or one scoped unavailable notice on failure."""
        entity = self.entities.get(result.request.entity or "")
        binding = entity.presentation if entity is not None else None
        _, name = self.registry.selections(binding, result.request.entity)
        if name is None and result.request.entity is not None:
            result.unclassified = result.records
            for bucket in result.series:
                bucket.unclassified = bucket.records
            result.notices.append(
                "No source analytics provider selected; generic record/date metrics are available."
            )
            return
        provider = self.registry.analytics.resolve(name) if name else None
        custom = ProviderAggregation(
            provider,
            AggregationContext(request=result.request, watermark=result.watermark),
            registered_name=name,
        )
        accumulator = DiscussionAccumulator(result)
        last_id = 0
        scope = BrowseCatalog.records(result.request.entity, result.request.target)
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
            self.add_batch(session, rows, custom, accumulator)
            last_id = rows[-1].id
        result.provider = custom.finish()
        if result.provider.notice:
            result.notices.append(result.provider.notice)
        accumulator.finish()

    def add_batch(
        self,
        session: Session,
        rows: list[RecordRow],
        custom: ProviderAggregation,
        accumulator: DiscussionAccumulator,
    ) -> None:
        """Classify each detached payload once and pass only selected rows to custom metrics."""
        schemas = {
            (schema.entity, schema.schema_version): schema
            for schema in [
                SchemaContext.from_snapshot(value)
                for value in RecordMaterializer.schemas(session, rows)
            ]
        }
        selected: set[int] = set()
        comments: list[RecordRow] = []
        custom_batch: list[AnalyticsRecord] = []
        for row, record in zip(rows, RecordMaterializer.records(session, rows), strict=True):
            schema = schemas[(record.entity, record.schema_version)]
            entity = self.entities.get(record.entity)
            schema.current_entity = entity
            binding = entity.presentation if entity else None
            classification = self.classifier.classify(record, schema, binding)
            accumulator.failed = accumulator.failed or classification.unavailable
            kind = classification.kind
            if kind in {"comment", "reply"}:
                comments.append(row)
            if accumulator.add(record, kind):
                if classification.unavailable:
                    custom.invalidate_classification(record.schema_version)
                selected.add(record.id)
                custom_batch.append(
                    AnalyticsRecord(record=record, schema_context=schema, kind=kind)
                )
        custom.add(custom_batch)
        accumulator.relationships(session, comments, selected)


class DiscussionAccumulator:
    """Own query-local numeric counts and classify date-selected activity independently of cohorts."""

    def __init__(self, result: AnalyticsDashboard) -> None:
        self.result: AnalyticsDashboard = result
        self.counts: Counter[str] = Counter()
        self.all_posts: set[int] = set()
        self.selected_posts: set[int] = set()
        self.comments_by_root: Counter[int | None] = Counter()
        self.selected_comments_by_root: Counter[int | None] = Counter()
        self.starts: list[datetime] = [bucket.start for bucket in result.series]
        self.failed: bool = False
        self.relationship_failure: bool = False
        for bucket in result.series:
            bucket.posts = bucket.comments = bucket.unclassified = 0

    def add(self, record: StoredRecord, kind: RecordKind) -> bool:
        """Keep known post IDs from all dates and count selected activity once."""
        if kind == "post":
            self.all_posts.add(record.id)
        timestamp = {
            "source_posted": record.source_posted_at,
            "first_published": record.first_published_at,
            "content_changed": record.content_changed_at,
        }[self.result.request.time_field]
        if not self.selected(timestamp, self.result):
            return False
        self.counts[kind] += 1
        if kind == "post":
            self.selected_posts.add(record.id)
        self.activity(timestamp, kind)
        return True

    def activity(self, timestamp: datetime | None, kind: RecordKind) -> None:
        """Put known selected dates in the already-clipped calendar series."""
        if timestamp is None:
            return
        index = bisect_right(self.starts, timestamp) - 1
        if index < 0 or timestamp >= self.result.series[index].end:
            return
        bucket = self.result.series[index]
        if kind == "post":
            bucket.posts = (bucket.posts or 0) + 1
        elif kind in {"comment", "reply"}:
            bucket.comments = (bucket.comments or 0) + 1
        else:
            bucket.unclassified = (bucket.unclassified or 0) + 1

    def relationships(
        self, session: Session, comments: list[RecordRow], selected: set[int]
    ) -> None:
        """Accumulate root counts using bounded SQL relationship queries."""
        if self.relationship_failure:
            return
        try:
            for identity, root in DiscussionRoots.resolve(session, comments).items():
                self.comments_by_root[root] += 1
                if identity in selected:
                    self.selected_comments_by_root[root] += 1
        except BrowseError:
            self.relationship_failure = True

    def finish(self) -> None:
        """Publish complete derived results and omit every measure affected by a failure."""
        result = self.result
        if self.failed:
            for bucket in result.series:
                bucket.posts = bucket.comments = bucket.unclassified = None
            result.notices.append(
                "Source classification unavailable; post/comment series and discussion statistics are omitted, not partial totals."
            )
            return
        result.posts = self.counts["post"]
        result.comments = self.counts["comment"] + self.counts["reply"]
        result.unclassified = self.counts["record"]
        if result.unclassified:
            result.notices.append(
                "Unclassified records retain generic counts and are excluded from discussion measures."
            )
        if self.relationship_failure:
            result.notices.append(
                "Discussion statistics unavailable because stored relationships are inconsistent; generic counts and classified activity remain available."
            )
            return
        result.orphan_comments = sum(
            count
            for root, count in self.selected_comments_by_root.items()
            if root not in self.all_posts
        )
        result.discussion = self.summary(
            Counter(self.comments_by_root[post] for post in self.selected_posts)
        )

    @staticmethod
    def selected(timestamp: datetime | None, result: AnalyticsDashboard) -> bool:
        """Match the SQL half-open scope without substituting another time for missing dates."""
        request = result.request
        if request.since is not None and (timestamp is None or timestamp < request.since):
            return False
        if request.until is not None and (timestamp is None or timestamp >= request.until):
            return False
        return True

    @staticmethod
    def summary(histogram: Counter[int]) -> DiscussionSummary:
        """Calculate exact median and fixed distribution bins from scalar per-post counts."""
        posts = sum(histogram.values())
        comments = sum(size * count for size, count in histogram.items())
        distribution = [0, 0, 0, 0, 0]
        ranks = ((posts - 1) // 2, posts // 2)
        middle: list[int] = []
        position = 0
        for size, count in sorted(histogram.items()):
            distribution[
                0 if size == 0 else 1 if size <= 5 else 2 if size <= 20 else 3 if size <= 100 else 4
            ] += count
            middle.extend(size for rank in ranks if position <= rank < position + count)
            position += count
        return DiscussionSummary(
            posts=posts,
            comments=comments,
            mean=comments / posts if posts else None,
            median=sum(middle) / 2 if posts else None,
            distribution=[
                DistributionBucket(label=label, posts=count)
                for label, count in zip(
                    ("0", "1–5", "6–20", "21–100", "101+"), distribution, strict=True
                )
            ],
        )
