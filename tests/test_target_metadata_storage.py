"""Prove descriptive updates and dated measurements share target publication atomicity."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from audre.domain.retrieval import CollectionCompletion
from audre.storage.database import Database
from audre.storage.tables import (
    FeedTrackingRow,
    PublicationRow,
    RecordRow,
    TargetMetricRow,
    TargetRow,
)
from audre.storage.tracking import CollectionTracking
from .test_retrieval_tracking import NOW, TrackingFixture


def test_descriptions_refresh_creation_date_is_immutable_and_every_count_is_recorded(
    database: Database,
) -> None:
    """SELECT/INSERT creates one target; later publications update it and retain equal observations."""
    fixture = TrackingFixture(database)
    first = fixture.collection(empty=True)
    first.completion.metadata.source_created_at = NOW - timedelta(days=1000)
    published = fixture.publish(first)
    second = fixture.collection(run_start=NOW + timedelta(hours=1), empty=True)
    second.completion.metadata.name = "Renamed"
    second.completion.metadata.description = "Updated description"
    second.completion.metadata.source_created_at = NOW - timedelta(days=10)
    later = fixture.publish(second)
    with database.read() as session:
        target = session.scalars(select(TargetRow)).one()
        assert target.name == "Renamed" and target.description == "Updated description"
        assert target.source_created_at == NOW - timedelta(days=1000)
        assert target.first_observed_at == NOW
        assert target.last_observed_at == NOW + timedelta(hours=1)
        assert target.publication_id == later.publication_id
        metrics = list(
            session.scalars(select(TargetMetricRow).order_by(TargetMetricRow.observed_at))
        )
        assert [row.member_count for row in metrics] == [10, 10]
        assert [row.publication_id for row in metrics] == [
            published.publication_id,
            later.publication_id,
        ]
        assert {row.target_id for row in metrics} == {target.id}
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 0


def test_creation_date_fills_once_null_measurement_does_not_copy_prior_count(
    database: Database,
) -> None:
    """Unavailable source data remains distinct from zero and later known values can fill creation."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    second = fixture.collection(run_start=NOW + timedelta(hours=1))
    second.completion.metadata.source_created_at = NOW - timedelta(days=100)
    second.completion.metadata.member_count = None
    second.completion.metadata.description = None
    fixture.publish(second)
    third = fixture.collection(run_start=NOW + timedelta(hours=2))
    third.completion.metadata.member_count = 0
    fixture.publish(third)
    with database.read() as session:
        target = session.scalars(select(TargetRow)).one()
        assert target.source_created_at == NOW - timedelta(days=100)
        assert list(
            session.scalars(
                select(TargetMetricRow.member_count).order_by(TargetMetricRow.observed_at)
            )
        ) == [10, None, 0]


def test_late_older_publication_keeps_current_description_and_retains_its_measurement(
    database: Database,
) -> None:
    """Concurrent profiles may finish out of order without overwriting newer descriptions."""
    fixture = TrackingFixture(database)
    newer = fixture.collection(run_start=NOW + timedelta(hours=1))
    newer.completion.metadata.name = "Newer"
    fixture.publish(newer)
    fixture.publish(fixture.collection())
    with database.read() as session:
        target = session.scalars(select(TargetRow)).one()
        assert target.name == "Newer" and target.first_observed_at == NOW
        assert session.scalar(select(func.count()).select_from(TargetMetricRow)) == 2


def test_failure_after_metadata_rolls_back_all_new_and_updated_state(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A late failure cannot publish descriptions, metric rows, records, aliases, or checkpoints."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    original = CollectionTracking.reconcile

    def fail(
        tracking: CollectionTracking,
        session: Session,
        completions: list[CollectionCompletion],
        publication_id: int,
    ) -> None:
        original(tracking, session, completions, publication_id)
        session.flush()
        raise RuntimeError("failure after metadata and tracking")

    monkeypatch.setattr(CollectionTracking, "reconcile", fail)
    update = fixture.collection(run_start=NOW + timedelta(hours=1))
    update.completion.metadata.name = "Must roll back"
    with pytest.raises(RuntimeError, match="after metadata"):
        fixture.publish(update)
    fresh = TrackingFixture(database, community="new")
    with pytest.raises(RuntimeError, match="after metadata"):
        fresh.publish(fresh.collection())
    with database.read() as session:
        assert session.scalars(select(TargetRow)).one().name == "Fixture"
        assert session.scalar(select(func.count()).select_from(TargetMetricRow)) == 1
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 1
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 2
        assert set(session.scalars(select(FeedTrackingRow.last_completed_run))) == {NOW}


def test_metadata_cannot_be_omitted_forged_or_reused_from_an_earlier_run(
    database: Database,
) -> None:
    """Publication revalidates completion evidence even if a pipeline mutates its model."""
    fixture = TrackingFixture(database)
    result = fixture.collection()
    values = result.completion.model_dump()
    del values["metadata"]
    with pytest.raises(ValidationError, match="metadata"):
        CollectionCompletion.model_validate(values)
    result.completion.metadata.target = "https://www.reddit.com/r/other/"
    with pytest.raises(ValidationError, match="canonical community"):
        fixture.publish(result)
    result.completion.metadata.target = fixture.scope.target
    result.completion.metadata.observed_at = NOW - timedelta(seconds=1)
    with pytest.raises(ValidationError, match="predates"):
        fixture.publish(result)
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 0


def test_same_target_isolated_by_entity(database: Database) -> None:
    """Distinct entity namespaces never share descriptions or measurements by URL alone."""
    for entity in ("one", "two"):
        fixture = TrackingFixture(database, entity=entity)
        fixture.publish(fixture.collection(empty=True))
    with database.read() as session:
        assert set(session.scalars(select(TargetRow.entity))) == {"one", "two"}
        assert session.scalar(select(func.count()).select_from(TargetMetricRow)) == 2
