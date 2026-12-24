"""Maintain recoverable desired search state inside authoritative data transactions."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.search.projection import SearchProjection
from audre.storage.tables import RecordObservationRow, RecordRow, SearchRecordRow, TargetRow


class SearchState:
    """Separate transactional intent from asynchronous confirmation by Meilisearch."""

    @staticmethod
    def refresh(session: Session, rows: Sequence[RecordRow]) -> None:
        """Record changed fingerprints without discarding a previously confirmed version."""
        targets = SearchProjection.targets(session, rows)
        for row in rows:
            document = SearchProjection.document(row, targets.get((row.entity, row.target)))
            state = session.get(SearchRecordRow, row.id)
            if state is None:
                state = SearchRecordRow(record_id=row.id, entity=row.entity)
                session.add(state)
            desired = str(document["fingerprint"])
            if state.desired != desired:
                state.failure = None
            state.desired = desired
            state.projection_version = SearchProjection.VERSION

    @classmethod
    def publication(cls, session: Session, publication_id: int) -> None:
        """Refresh observed records and existing records whose target metadata was published."""
        session.flush()
        observed = (
            select(RecordObservationRow.record_id)
            .where(
                RecordObservationRow.record_id == RecordRow.id,
                RecordObservationRow.publication_id == publication_id,
            )
            .exists()
        )
        described = (
            select(TargetRow.id)
            .where(
                TargetRow.entity == RecordRow.entity,
                TargetRow.canonical_target == RecordRow.target,
                TargetRow.publication_id == publication_id,
            )
            .exists()
        )
        after = 0
        while True:
            rows = list(
                session.scalars(
                    select(RecordRow)
                    .where(observed | described, RecordRow.id > after)
                    .order_by(RecordRow.id)
                    .limit(250)
                )
            )
            if not rows:
                return
            cls.refresh(session, rows)
            after = rows[-1].id
            session.flush()

    @staticmethod
    def deleting(session: Session, rows: Sequence[RecordRow]) -> None:
        """Preserve deletions through outages, including never-confirmed remote submissions."""
        for row in rows:
            state = session.get(SearchRecordRow, row.id)
            if state is None:
                state = SearchRecordRow(
                    record_id=row.id, entity=row.entity, projection_version=SearchProjection.VERSION
                )
                session.add(state)
            state.desired = None
            state.failure = None
