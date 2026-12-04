"""Inspect stored entity data and clear collection scopes under publication ownership."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.orm import Session

from audre.domain.contracts import Contract, Outcome
from audre.domain.collection_views import CollectionSummary, DataCounts
from audre.domain.errors import ConfigurationError
from audre.domain.target_views import TargetInfo
from audre.storage.database import Database
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.target_queries import TargetQueries
from audre.storage.tables import (
    EntityRow,
    FeedTrackingRow,
    RecordObservationRow,
    RecordRow,
    RevisionRow,
    RunRow,
    TargetResolutionRow,
    TargetRow,
    TargetMetricRow,
)


class DataSummary(Contract):
    """Describe the exact stored scope, including verified empty targets."""

    entity: str
    target: str | None
    targets: list[str]
    counts: DataCounts
    first_published_at: datetime | None
    last_retrieved_at: datetime | None
    last_collection_at: datetime | None


class DataInspection(Contract):
    """Add descriptive target inspection without expanding deletion previews."""

    data_summary: DataSummary
    target_metadata: list[TargetInfo]


class DataService:
    """Keep inspection and transactional cleanup independent of CLI presentation."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    def inspect(self, entity: str, target: str | None = None) -> DataInspection:
        """Read scope counts and current target metadata in the same snapshot."""
        with self.database.read() as session:
            summary = self._summary(session, entity, target)
            return DataInspection(
                data_summary=summary,
                target_metadata=TargetQueries.details(session, entity, summary.targets),
            )

    def list(self) -> list[dict[str, str | int]]:
        """List stored namespaces and current record counts, including empty entities."""
        with self.database.read() as session:
            rows = session.execute(
                select(EntityRow.name, func.count(RecordRow.id))
                .outerjoin(RecordRow, RecordRow.entity == EntityRow.name)
                .group_by(EntityRow.name)
                .order_by(EntityRow.name)
            )
            return [{"entity": name, "records": count} for name, count in rows]

    @staticmethod
    def targets(entity: str) -> Select[str]:
        """Select distinct canonical targets from stored records and collection evidence."""
        return TargetQueries.identifiers(entity).order_by("target")

    @staticmethod
    def records(entity: str, target: str | None) -> Select[int]:
        """Select record identities without materializing payloads."""
        statement = select(RecordRow.id).where(RecordRow.entity == entity)
        return statement.where(RecordRow.target == target) if target is not None else statement

    @staticmethod
    def feeds(entity: str, target: str | None) -> Select[FeedTrackingRow]:
        """Select coverage even when a completed collection yielded no records."""
        statement = select(FeedTrackingRow).where(FeedTrackingRow.entity == entity)
        return (
            statement.where(FeedTrackingRow.target == target) if target is not None else statement
        )

    @staticmethod
    def aliases(entity: str, target: str | None) -> Select[TargetResolutionRow]:
        """Select all requested aliases pointing to the canonical scope."""
        statement = select(TargetResolutionRow).where(TargetResolutionRow.entity == entity)
        return (
            statement.where(TargetResolutionRow.resolved == target)
            if target is not None
            else statement
        )

    def show(self, entity: str, target: str | None = None) -> DataSummary:
        """Read one consistent summary and resolve an exact requested target alias."""
        with self.database.read() as session:
            return self._summary(session, entity, target)

    @staticmethod
    def target_rows(entity: str, target: str | None) -> Select[int]:
        """Select descriptive rows and their dependent measurements for the requested scope."""
        statement = select(TargetRow.id).where(TargetRow.entity == entity)
        return (
            statement.where(TargetRow.canonical_target == target)
            if target is not None
            else statement
        )

    def _summary(self, session: Session, entity: str, target: str | None) -> DataSummary:
        """Validate scope and count dependent objects in the caller's snapshot."""
        if session.get(EntityRow, entity) is None:
            raise ConfigurationError(f"Unknown stored entity: {entity}")
        targets = list(session.scalars(self.targets(entity)))
        if target is not None:
            resolved = session.scalar(
                select(TargetResolutionRow.resolved).where(
                    TargetResolutionRow.entity == entity, TargetResolutionRow.requested == target
                )
            )
            target = resolved if resolved is not None else target
            if target not in targets:
                raise ConfigurationError(f"Unknown stored target for entity {entity}: {target}")
            targets = [target]
        measured = self.measure(session, entity, target)
        return DataSummary(
            targets=targets,
            **measured.model_dump(exclude={"latest_publication"}),
        )

    def measure(self, session: Session, entity: str, target: str | None) -> CollectionSummary:
        """Count a validated scope without enumerating targets or loading record payloads."""
        records = self.records(entity, target)
        feeds = self.feeds(entity, target)
        aliases = self.aliases(entity, target)
        target_rows = self.target_rows(entity, target)
        count, first, latest = session.execute(
            records.with_only_columns(
                func.count(RecordRow.id),
                func.min(RecordRow.first_published_at),
                func.max(RecordRow.retrieved_at),
            )
        ).one()
        return CollectionSummary(
            entity=entity,
            target=target,
            counts=DataCounts(
                targets=session.scalar(select(func.count()).select_from(target_rows.subquery()))
                or 0,
                target_metrics=session.scalar(
                    select(func.count())
                    .select_from(TargetMetricRow)
                    .where(TargetMetricRow.target_id.in_(target_rows))
                )
                or 0,
                records=count,
                revisions=session.scalar(
                    select(func.count())
                    .select_from(RevisionRow)
                    .where(RevisionRow.record_id.in_(records))
                )
                or 0,
                observations=session.scalar(
                    select(func.count())
                    .select_from(RecordObservationRow)
                    .where(RecordObservationRow.record_id.in_(records))
                )
                or 0,
                feed_checkpoints=session.scalar(
                    feeds.with_only_columns(func.count()).select_from(FeedTrackingRow)
                )
                or 0,
                target_aliases=session.scalar(
                    aliases.with_only_columns(func.count()).select_from(TargetResolutionRow)
                )
                or 0,
            ),
            first_published_at=first,
            last_retrieved_at=latest,
            last_collection_at=session.scalar(
                feeds.with_only_columns(func.max(FeedTrackingRow.last_completed_run))
            ),
        )

    def clear(
        self,
        entity: str,
        target: str | None,
        confirm: Callable[[DataSummary], bool],
    ) -> DataSummary | None:
        """Preview and confirm under ownership, then remove the scope atomically.

        No database transaction remains open while waiting for human input.
        :return: Removed counts, or None when confirmation is declined.
        :raises OwnershipUnavailable: If publication or a collection run is active.
        """
        with Ownership(self.database).publication([entity], timeout=0):
            with self.database.read() as session:
                terminal = [str(outcome) for outcome in Outcome if outcome.terminal]
                active = session.scalar(
                    select(RunRow.id).where(RunRow.outcome.not_in(terminal)).limit(1)
                )
                if active is not None:
                    raise OwnershipUnavailable(
                        "Collection is active in this database; wait for it to finish. "
                        + "Use audre status to inspect runs and reconcile abandoned local runs."
                    )
                summary = self._summary(session, entity, target)
                records = self.records(entity, summary.target)
                outside_child = session.scalar(
                    select(RecordRow.id)
                    .where(RecordRow.parent_id.in_(records), RecordRow.id.not_in(records))
                    .limit(1)
                )
                if outside_child is not None:
                    raise ConfigurationError(
                        "Another target contains children of these records; clear the whole entity instead"
                    )
            if not confirm(summary):
                return None
            logging.getLogger(__name__).debug(
                "Clearing stored entity %s, target %s", entity, summary.target
            )
            with self.database.transaction() as session:
                self.delete_scope(session, entity, summary.target)
            return summary

    def delete_scope(self, session: Session, entity: str, target: str | None) -> None:
        """Delete dependents first and detach internal parents before removing records."""
        records = self.records(entity, target)
        from audre.search.state import SearchState

        SearchState.deleting(
            session, list(session.scalars(select(RecordRow).where(RecordRow.id.in_(records))))
        )
        session.flush()
        record_scope = records.whereclause
        feed_scope = self.feeds(entity, target).whereclause
        alias_scope = self.aliases(entity, target).whereclause
        assert record_scope is not None and feed_scope is not None and alias_scope is not None
        session.execute(
            delete(RecordObservationRow).where(RecordObservationRow.record_id.in_(records))
        )
        session.execute(delete(RevisionRow).where(RevisionRow.record_id.in_(records)))
        session.execute(update(RecordRow).where(record_scope).values(parent_id=None))
        session.execute(delete(RecordRow).where(record_scope))
        session.execute(delete(FeedTrackingRow).where(feed_scope))
        session.execute(delete(TargetResolutionRow).where(alias_scope))
        target_rows = self.target_rows(entity, target)
        session.execute(delete(TargetMetricRow).where(TargetMetricRow.target_id.in_(target_rows)))
        session.execute(delete(TargetRow).where(TargetRow.id.in_(target_rows)))
