"""Verify unavailable ancestry and later resolution through real publication and queries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from audre.domain.contracts import (
    AttemptId,
    CollectedRecord,
    Entity,
    IdentityDefinition,
    RunId,
    StoredRecord,
)
from audre.domain.errors import AudreError
from audre.domain.queries import RecordQuery
from audre.storage.database import Database
from audre.storage.history import CollectionHistory
from audre.storage.publication import PublicationContext, PublicationResult, Publisher
from audre.storage.queries import RecordQueries
from audre.storage.tables import RevisionRow


class AncestryFixture:
    """Construct source references without inventing unavailable ancestor content."""

    def __init__(self, database: Database, entity: str = "discussion") -> None:
        self.database: Database = database
        self.entity: Entity = Entity(
            name=entity,
            display_name=entity,
            identity=IdentityDefinition(fields=["id"]),
            payload_schema={"type": "object", "required": ["id", "content"]},
            tracking_policy="version",
        )
        self.now: datetime = datetime(2026, 11, 28, 12, tzinfo=UTC)

    @staticmethod
    def identity(value: str) -> str:
        """Match the fixture entity's generic identity encoding."""
        return json.dumps([value])

    def record(
        self,
        value: str,
        parent: str | None = None,
        *,
        unavailable: bool = False,
        root: str = "root",
        target: str = "community",
    ) -> CollectedRecord:
        """Supply explicit root and availability evidence only for a real child."""
        return CollectedRecord(
            entity=self.entity.name,
            source_identity=self.identity(value),
            source_parent_identity=self.identity(parent) if parent else None,
            source_root_identity=self.identity(root) if parent else None,
            parent_unavailable_reason="removed" if unavailable else None,
            parent_verified_at=self.now if unavailable else None,
            target=target,
            retrieved_at=self.now,
            payload={"id": value, "content": f"observed {value}"},
        )

    def publish(self, *records: CollectedRecord) -> PublicationResult:
        """Commit against real schema, ownership, and provenance boundaries."""
        return Publisher(self.database).publish(
            records,
            {self.entity.name: self.entity},
            PublicationContext(
                run_id=RunId(value=uuid4()),
                attempt_id=AttemptId(value=uuid4()),
                profile="default",
                plan="collect",
            ),
            self.now,
        )


def test_unavailable_parent_is_truthful_and_later_resolves_atomically(database: Database) -> None:
    """Late ancestor discovery changes hierarchy with provenance and preserves the old revision."""
    fixture = AncestryFixture(database)
    first = fixture.publish(fixture.record("reply", "parent", unavailable=True))
    query = RecordQuery(mode="new_in_context", record_ids=first.record_ids)
    before = RecordQueries(database).query(query)
    assert len(before.records) == 1
    child = before.records[0].record
    assert child.parent_status == "unavailable" and child.parent_id is None
    assert child.source_parent_identity == fixture.identity("parent")
    assert child.source_root_identity == fixture.identity("root")
    assert StoredRecord.model_validate_json(child.model_dump_json()) == child
    fixture.now += timedelta(hours=1)
    second = fixture.publish(fixture.record("root"), fixture.record("parent", "root"))
    assert second.inserted == 2 and second.updated == 1
    after = RecordQueries(database).query(query)
    assert [item.record.payload["id"] for item in after.records] == ["root", "parent", "reply"]
    assert [item.is_match for item in after.records] == [False, False, True]
    resolved = after.records[-1].record
    assert resolved.parent_status == "resolved"
    assert resolved.parent_unavailable_reason is None and resolved.parent_verified_at is None
    assert resolved.id == child.id and resolved.retrieved_at == child.retrieved_at
    with database.read() as session:
        revision = session.scalar(select(RevisionRow).where(RevisionRow.record_id == child.id))
        assert revision is not None
        assert revision.snapshot["parent_id"] is None
        assert revision.snapshot["parent_unavailable_reason"] == "removed"


def test_unknown_parent_without_availability_evidence_is_not_publishable(
    database: Database,
) -> None:
    """A loading or extraction failure cannot masquerade as a confirmed missing ancestor."""
    fixture = AncestryFixture(database)
    with pytest.raises(AudreError, match="Parent must"):
        fixture.publish(fixture.record("reply", "missing"))
    assert RecordQueries(database).query(RecordQuery()).total_matches == 0


def test_late_resolution_rejects_cycles_and_rolls_back_new_ancestors(database: Database) -> None:
    """Resolving a newly discovered ancestor must not close a cycle through the child."""
    fixture = AncestryFixture(database)
    first = fixture.publish(fixture.record("a", "b", unavailable=True))
    with pytest.raises(AudreError, match="cycle"):
        fixture.publish(fixture.record("b", "a"))
    page = RecordQueries(database).query(RecordQuery())
    assert page.total_matches == 1 and page.snapshot_publication == first.publication_id
    assert page.records[0].record.parent_status == "unavailable"


def test_parent_scope_and_root_identity_cannot_be_substituted(database: Database) -> None:
    """Explicit root evidence and community ownership are checked against actual ancestors."""
    fixture = AncestryFixture(database)
    fixture.publish(fixture.record("root"))
    with pytest.raises(AudreError, match="different target"):
        fixture.publish(fixture.record("child", "root", target="other"))
    with pytest.raises(AudreError, match="root contradicts"):
        fixture.publish(fixture.record("child", "root", root="invented"))
    assert RecordQueries(database).query(RecordQuery()).total_matches == 1


def test_unavailable_parent_never_resolves_across_entity_grants(database: Database) -> None:
    """Identical source keys in another namespace cannot supply hidden context."""
    first = AncestryFixture(database)
    child = first.publish(first.record("child", "root", unavailable=True))
    other = AncestryFixture(database, "private")
    other.publish(other.record("root"))
    allowed = RecordQueries(database).query(
        RecordQuery(record_ids=child.record_ids, mode="new_in_context"),
        allowed_entities=frozenset({"discussion"}),
    )
    assert len(allowed.records) == 1
    assert allowed.records[0].record.parent_status == "unavailable"
    denied = RecordQueries(database).query(
        RecordQuery(record_ids=child.record_ids, mode="new_in_context"),
        allowed_entities=frozenset({"private"}),
    )
    assert denied.total_matches == 0 and denied.records == [] and denied.schemas == []


def test_relationship_resolution_preserves_fixed_query_membership(database: Database) -> None:
    """A cursor keeps its match horizon while returning truthful current ancestor context."""
    fixture = AncestryFixture(database)
    fixture.publish(
        fixture.record("one", "root", unavailable=True),
        fixture.record("two", "root", unavailable=True),
    )
    request = RecordQuery(mode="new_in_context", page_size=1)
    first = RecordQueries(database).query(request)
    assert first.next_cursor is not None
    fixture.now += timedelta(hours=1)
    fixture.publish(fixture.record("root"))
    following = RecordQueries(database).query(
        request.model_copy(update={"cursor": first.next_cursor})
    )
    assert following.snapshot_publication == first.snapshot_publication
    assert following.total_matches == 2
    assert [(item.record.payload["id"], item.is_match) for item in following.records] == [
        ("root", False),
        ("two", True),
    ]


def test_collection_history_is_scoped_detached_and_preserves_relationship_evidence(
    database: Database,
) -> None:
    """History lookup supplies usable ancestor metadata without returning another target's data."""
    fixture = AncestryFixture(database)
    root = fixture.record("root")
    child = fixture.record("child", "root")
    unavailable = fixture.record("reply", "missing", unavailable=True)
    fixture.publish(root, child, unavailable, fixture.record("elsewhere", target="other"))
    history = CollectionHistory(database)
    history.batch_size = 2
    wanted = [record.source_identity for record in (root, child, unavailable)]
    found = history.lookup(
        "discussion",
        "community",
        [*wanted, wanted[0], fixture.identity("elsewhere"), fixture.identity("absent")],
    )
    assert set(found) == set(wanted)
    assert found[child.source_identity].source_parent_identity == root.source_identity
    assert found[unavailable.source_identity].parent_unavailable_reason == "removed"
    assert history.lookup("private", "community", wanted) == {}
    assert history.lookup("discussion", "other", wanted) == {}
    fixture.now += timedelta(hours=1)
    fixture.publish(root.model_copy(update={"payload": root.payload | {"content": "updated"}}))
    assert found[root.source_identity].payload == root.payload
    assert (
        history.lookup("discussion", "community", [root.source_identity])[
            root.source_identity
        ].payload["content"]
        == "updated"
    )
