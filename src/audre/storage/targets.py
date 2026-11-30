"""Publish current target descriptions and dated metrics in the caller's transaction."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.domain.errors import AudreError
from audre.domain.retrieval import CollectionCompletion
from audre.storage.tables import TargetMetricRow, TargetRow
from audre.storage.tracking import CollectionTracking


class TargetPublisher:
    """Resolve existing rows explicitly under entity publication ownership."""

    @staticmethod
    def reconcile(
        session: Session, completions: Sequence[CollectionCompletion], publication_id: int
    ) -> None:
        """Insert missing targets, refresh descriptions, and append every observed measurement."""
        for completion in completions:
            scope, metadata = completion.scope, completion.metadata
            digest = CollectionTracking.digest(scope.target)
            row = session.scalar(
                select(TargetRow).where(
                    TargetRow.entity == scope.entity,
                    TargetRow.site == scope.site,
                    TargetRow.target_digest == digest,
                )
            )
            if row is None:
                row = TargetRow(
                    entity=scope.entity,
                    site=scope.site,
                    target_digest=digest,
                    canonical_target=scope.target,
                    first_observed_at=metadata.observed_at,
                    last_observed_at=metadata.observed_at,
                    publication_id=publication_id,
                )
                session.add(row)
            elif row.canonical_target != scope.target:
                raise AudreError("Target metadata digest collision")
            if row.source_created_at is None:
                row.source_created_at = metadata.source_created_at
            if metadata.observed_at >= row.last_observed_at:
                row.name = metadata.name
                row.description = metadata.description
                row.last_observed_at = metadata.observed_at
                row.publication_id = publication_id
            row.first_observed_at = min(row.first_observed_at, metadata.observed_at)
            session.flush()
            session.add(
                TargetMetricRow(
                    target_id=row.id,
                    publication_id=publication_id,
                    observed_at=metadata.observed_at,
                    member_count=metadata.member_count,
                )
            )
