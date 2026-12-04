"""Prove feed tracking and source records share one real database transaction."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

from alembic import command
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from audre.domain.contracts import AttemptId, CollectedRecord, Entity, IdentityDefinition, RunId
from audre.domain.errors import ConfigurationError
from audre.domain.targets import TargetMetadata
from audre.domain.retrieval import (
    CollectionCompletion,
    CollectionScope,
    FeedCompletion,
    FeedObservation,
    TargetCollection,
)
from audre.storage.database import Database
from audre.storage.publication import PublicationContext, PublicationResult, Publisher
from audre.storage.tables import FeedTrackingRow, PublicationRow, RecordRow, TargetResolutionRow
from audre.storage.tracking import CollectionTracking

NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)


class TrackingFixture:
    """Construct genuine schema-valid source records with coupled completion evidence."""

    def __init__(
        self, database: Database, entity: str = "discussion", community: str = "fixture"
    ) -> None:
        self.database: Database = database
        self.entity: Entity = Entity(
            name=entity,
            display_name=entity,
            identity=IdentityDefinition(fields=["id"], include_target=True),
            payload_schema={
                "type": "object",
                "required": ["id", "node_type"],
                "properties": {
                    "id": {"type": "string"},
                    "node_type": {"enum": ["post", "comment"]},
                },
                "additionalProperties": False,
            },
        )
        self.scope: CollectionScope = CollectionScope(
            entity=entity, site="reddit", target=f"https://www.reddit.com/r/{community}/"
        )
        self.community: str = community

    def collection(self, *, run_start: datetime = NOW, empty: bool = False) -> TargetCollection:
        """Build two verified feeds, optionally with no new records at all."""
        records: list[CollectedRecord] = []
        passes: list[FeedCompletion] = []
        root = json.dumps([self.scope.target, "post"], separators=(",", ":"))
        for name, kind, age in (("posts", "post", 3), ("comments", "comment", 2)):
            source = json.dumps([self.scope.target, kind], separators=(",", ":"))
            timestamp = NOW - timedelta(hours=age)
            if not empty:
                records.append(
                    CollectedRecord(
                        entity=self.entity.name,
                        source_identity=source,
                        source_parent_identity=root if kind == "comment" else None,
                        target=self.scope.target,
                        retrieved_at=run_start,
                        source_posted_at=timestamp,
                        payload={"id": kind, "node_type": kind},
                    )
                )
            passes.append(
                FeedCompletion.model_validate(
                    {
                        "pass_name": name,
                        "cutoff": run_start - timedelta(days=7),
                        "reason": "feed_exhausted",
                        "observations": (
                            []
                            if empty
                            else [FeedObservation(source_identity=source, created_at=timestamp)]
                        ),
                    }
                )
            )
        return TargetCollection(
            records=records,
            completion=CollectionCompletion(
                scope=self.scope,
                requested_target=self.scope.target.rstrip("/"),
                source_target_id=self.community,
                run_start=run_start,
                metadata=TargetMetadata(
                    target=self.scope.target,
                    observed_at=run_start,
                    name="Fixture",
                    description="",
                    source_created_at=None,
                    member_count=10,
                ),
                passes=list(passes),
            ),
        )

    def publish(self, collection: TargetCollection) -> PublicationResult:
        """Use the real publisher with a distinct run/attempt for each commit."""
        return Publisher(self.database).publish(
            collection.records,
            {self.entity.name: self.entity},
            PublicationContext(
                run_id=RunId(value=uuid4()),
                attempt_id=AttemptId(value=uuid4()),
                profile="default",
                plan="collect",
            ),
            NOW + timedelta(days=1),
            collections=[collection.completion],
        )


def test_coupled_tracking_commits_with_records_and_aliases(database: Database) -> None:
    """Both feed timestamps share the durable publication that inserted their source records."""
    fixture = TrackingFixture(database)
    published = fixture.publish(fixture.collection())
    assert published.inserted == 2
    tracking = CollectionTracking(database).read(fixture.scope)
    assert tracking["posts"].newest_timestamp == NOW - timedelta(hours=3)
    assert tracking["comments"].newest_timestamp == NOW - timedelta(hours=2)
    assert {item.publication_id for item in tracking.values()} == {published.publication_id}
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(TargetResolutionRow)) == 1
    assert CollectionTracking(database).read(fixture.scope) == tracking


def test_tracking_failure_rolls_back_records_aliases_and_publication(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception after tracking reconciliation leaves no part of a plan committed."""
    original = CollectionTracking.reconcile

    def fail_after_tracking(
        tracking: CollectionTracking,
        session: Session,
        completions: list[CollectionCompletion],
        publication_id: int,
    ) -> None:
        original(tracking, session, completions, publication_id)
        session.flush()
        raise RuntimeError("controlled publication failure")

    monkeypatch.setattr(CollectionTracking, "reconcile", fail_after_tracking)
    fixture = TrackingFixture(database)
    with pytest.raises(RuntimeError, match="controlled publication"):
        fixture.publish(fixture.collection())
    with database.read() as session:
        for table in (RecordRow, FeedTrackingRow, PublicationRow, TargetResolutionRow):
            assert session.scalar(select(func.count()).select_from(table)) == 0


def test_invalid_completion_cannot_modify_existing_publication(database: Database) -> None:
    """The publisher revalidates copied or mutated proposals before entering its transaction."""
    fixture = TrackingFixture(database)
    collection = fixture.collection()
    fixture.publish(collection)
    original = CollectionTracking(database).read(fixture.scope)
    malformed = (
        collection.completion.model_copy(update={"passes": collection.completion.passes[:1]}),
        collection.completion.model_copy(
            update={"scope": fixture.scope.model_copy(update={"entity": "undeclared"})}
        ),
    )
    for completion in malformed:
        with pytest.raises((ValidationError, ConfigurationError)):
            fixture.publish(collection.model_copy(update={"completion": completion}))
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 1
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 2
    assert CollectionTracking(database).read(fixture.scope) == original


def test_empty_completion_retains_checkpoint_and_stale_attempt_cannot_replace_metadata(
    database: Database,
) -> None:
    """Replayed older work cannot move source timestamps or completion provenance backward."""
    fixture = TrackingFixture(database)
    first = fixture.publish(fixture.collection())
    fixture.publish(fixture.collection(run_start=NOW - timedelta(hours=1)))
    after_stale = CollectionTracking(database).read(fixture.scope)
    assert {item.publication_id for item in after_stale.values()} == {first.publication_id}
    second = fixture.publish(fixture.collection(run_start=NOW + timedelta(hours=1), empty=True))
    after_empty = CollectionTracking(database).read(fixture.scope)
    assert after_empty["comments"].newest_timestamp == NOW - timedelta(hours=2)
    assert {item.last_completed_run for item in after_empty.values()} == {NOW + timedelta(hours=1)}
    assert {item.publication_id for item in after_empty.values()} == {second.publication_id}


def test_empty_initial_collection_and_scope_isolation(database: Database) -> None:
    """A verified empty community has durable provenance without fabricated records."""
    fixture = TrackingFixture(database)
    empty = fixture.publish(fixture.collection(empty=True))
    assert empty.inserted == 0
    tracking = CollectionTracking(database).read(fixture.scope)
    assert all(item.newest_timestamp is None for item in tracking.values())
    assert all(item.publication_id == empty.publication_id for item in tracking.values())
    for other in (
        TrackingFixture(database, entity="other"),
        TrackingFixture(database, community="different"),
    ):
        assert all(
            item.last_completed_run is None
            for item in CollectionTracking(database).read(other.scope).values()
        )
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 0
        assert session.scalar(select(func.count()).select_from(TargetResolutionRow)) == 1


def test_tracking_upgrade_preserves_records_without_inventing_feed_coverage(
    database: Database,
) -> None:
    """Upgrading a populated database creates empty feed tracking, not inferred maxima."""
    fixture = TrackingFixture(database)
    published = fixture.publish(fixture.collection())
    with database.engine.begin() as connection:
        config = database.migration_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0003")
    database.upgrade()
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 2
        assert session.get(PublicationRow, published.publication_id) is not None
        assert session.scalar(select(func.count()).select_from(FeedTrackingRow)) == 0
    assert all(
        item.newest_timestamp is None
        for item in CollectionTracking(database).read(fixture.scope).values()
    )
