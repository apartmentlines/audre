"""Keep transactional search refresh proportional to the published target scope."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from audre.domain.contracts import JsonObject
from audre.search.projection import SearchProjection
from audre.storage.database import Database
from audre.storage.tables import RecordRow, SearchRecordRow, TargetRow
from .test_parent_resolution import AncestryFixture
from .test_retrieval_tracking import NOW, TrackingFixture
from .test_publication import PublicationFixture


@pytest.mark.parametrize("description", ["Updated description", None])
def test_metadata_only_publication_refreshes_its_existing_records(
    database: Database, monkeypatch: pytest.MonkeyPatch, description: str | None
) -> None:
    """Old records inherit current descriptions without reprojecting unrelated targets/entities."""
    selected = TrackingFixture(database)
    unrelated = TrackingFixture(database, community="unrelated")
    other_entity = TrackingFixture(database, entity="other")
    for fixture in (selected, unrelated, other_entity):
        fixture.publish(fixture.collection())
    projected: set[int] = set()
    original = SearchProjection.document

    def document(row: RecordRow, target: TargetRow | None = None) -> JsonObject:
        """Observe the records processed while the SQLite publication writer is held."""
        projected.add(row.id)
        return original(row, target)

    with database.read() as session:
        before = {row.record_id: row.desired for row in session.scalars(select(SearchRecordRow))}
        expected = set(
            session.scalars(
                select(RecordRow.id).where(
                    RecordRow.entity == selected.entity.name,
                    RecordRow.target == selected.scope.target,
                )
            )
        )
    update = selected.collection(run_start=NOW + timedelta(hours=1), empty=True)
    update.completion.metadata.name = "Renamed"
    update.completion.metadata.description = description
    monkeypatch.setattr(SearchProjection, "document", document)
    result = selected.publish(update)
    assert result.record_ids == []
    assert projected == expected
    with database.read() as session:
        for row in session.scalars(select(SearchRecordRow)):
            assert (row.desired != before[row.record_id]) == (row.record_id in expected)
        target = session.scalars(
            select(TargetRow).where(
                TargetRow.entity == selected.entity.name,
                TargetRow.canonical_target == selected.scope.target,
            )
        ).one()
        for row in session.scalars(select(RecordRow).where(RecordRow.id.in_(expected))):
            state = session.get(SearchRecordRow, row.id)
            assert state is not None and state.desired == original(row, target)["fingerprint"]


def test_generic_publication_refreshes_observations_without_target_metadata(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A generic record update needs no completion metadata and leaves other records alone."""
    fixture = PublicationFixture(database)
    fixture.publish([fixture.record("one"), fixture.record("two")])
    projected: list[str] = []
    original = SearchProjection.document

    def document(row: RecordRow, target: TargetRow | None = None) -> JsonObject:
        """Retain the search workload separately from the resulting persisted fingerprint."""
        projected.append(row.source_identity)
        return original(row, target)

    monkeypatch.setattr(SearchProjection, "document", document)
    fixture.publish([fixture.record("one", {"content": "changed"})])
    assert projected == ['["one"]']
    with database.read() as session:
        row = session.scalars(select(RecordRow).where(RecordRow.source_identity == '["one"]')).one()
        state = session.get(SearchRecordRow, row.id)
        assert state is not None and state.desired == original(row)["fingerprint"]


def test_late_parent_resolution_refreshes_existing_child_search_state(database: Database) -> None:
    """Publication observations include a repaired child even when only ancestors were collected."""
    fixture = AncestryFixture(database)
    child_id = fixture.publish(fixture.record("reply", "parent", unavailable=True)).record_ids[0]
    with database.read() as session:
        prior = session.get(SearchRecordRow, child_id)
        assert prior is not None
        fingerprint = prior.desired
    published = fixture.publish(fixture.record("root"), fixture.record("parent", "root"))
    assert child_id in published.record_ids
    with database.read() as session:
        child = session.get(RecordRow, child_id)
        state = session.get(SearchRecordRow, child_id)
        assert child is not None and child.parent_id is not None
        assert state is not None and state.desired != fingerprint
        assert state.desired == SearchProjection.document(child)["fingerprint"]
