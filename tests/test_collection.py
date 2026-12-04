"""Verify source hierarchy, configured identity and explicit source observations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from audre.config.entities import EntityLoader
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.contracts import Entity
from audre.domain.errors import AudreError, ConfigurationError
from audre.sites.collection import RecordNormalizer, SourceItem, SourceReference


@pytest.fixture
def discussion_entity(tmp_path: Path) -> Entity:
    """Use the installed starter schema and identity rules without site-specific storage."""
    del tmp_path
    Initializer().initialize()
    return EntityLoader(PathResolver().resolve().paths.config_dir).load("facebook_groups")


def test_normalize_nested_records_and_omitted_values(discussion_entity: Entity) -> None:
    """Unordered observations retain direct reply parents and unknown dates without defaults."""
    observed = datetime(2026, 11, 28, tzinfo=UTC)
    post = SourceItem(kind="post", id="1", payload={"kind": "post", "id": "1", "content": "post"})
    comment = SourceItem(
        kind="comment",
        id="1",
        parent=SourceReference(kind="post", id="1"),
        posted_at=observed - timedelta(hours=1),
        payload={"kind": "comment", "id": "1", "content": "comment"},
    )
    reply = SourceItem(
        kind="reply",
        id="2",
        parent=SourceReference(kind="comment", id="1"),
        payload={"kind": "reply", "id": "2", "content": None},
    )
    nested = SourceItem(
        kind="reply",
        id="3",
        parent=SourceReference(kind="reply", id="2"),
        payload={"kind": "reply", "id": "3", "content": "nested", "author": {"name": "fixture"}},
    )
    normalizer = RecordNormalizer(discussion_entity)
    records = normalizer.records([nested, reply, post, comment, post], "group-a", observed)
    assert [record.payload["id"] for record in records] == ["1", "1", "2", "3"]
    assert [record.source_parent_identity for record in records] == [
        None,
        records[0].source_identity,
        records[1].source_identity,
        records[2].source_identity,
    ]
    assert records[0].source_posted_at is None
    assert records[1].source_posted_at == observed - timedelta(hours=1)
    assert records[0].payload == post.payload | {"node_type": "post"}
    assert records[2].payload["content"] is None
    assert (
        normalizer.records([post], "group-b", observed)[0].source_identity
        != records[0].source_identity
    )


def test_reject_ambiguous_hierarchy_and_identity(discussion_entity: Entity) -> None:
    """Missing parents, cycles and inconsistent observations cannot become published records."""
    normalizer = RecordNormalizer(discussion_entity)
    now = datetime.now(UTC)
    first = SourceItem(
        kind="reply",
        id="a",
        parent=SourceReference(kind="reply", id="b"),
        payload={"kind": "reply", "id": "a", "content": "one"},
    )
    second = SourceItem(
        kind="reply",
        id="b",
        parent=SourceReference(kind="reply", id="a"),
        payload={"kind": "reply", "id": "b", "content": "two"},
    )
    for items in ([first], [first, second]):
        with pytest.raises(AudreError, match="missing parent or cycle"):
            normalizer.records(items, "group", now)
    changed = first.model_copy(update={"payload": first.payload | {"content": "changed"}})
    with pytest.raises(AudreError, match="Conflicting observations"):
        normalizer.records([first, changed], "group", now)
    with pytest.raises(ValidationError, match="Only posts"):
        SourceItem(
            kind="comment", id="orphan", payload={"kind": "comment", "id": "orphan", "content": "x"}
        )


def test_normalizer_reuses_committed_ancestors_without_retrieving_their_payloads(
    discussion_entity: Entity,
) -> None:
    """A fresh nested reply can reference stored ancestry outside the current batch."""
    now = datetime(2026, 11, 28, tzinfo=UTC)
    normalizer = RecordNormalizer(discussion_entity)
    post = SourceItem(
        kind="post", id="root", payload={"kind": "post", "id": "root", "content": "root"}
    )
    comment = SourceItem(
        kind="comment",
        id="parent",
        parent=SourceReference(kind="post", id="root"),
        payload={"kind": "comment", "id": "parent", "content": "parent"},
    )
    committed = normalizer.records([post, comment], "group", now)
    reply = SourceItem(
        kind="reply",
        id="new",
        parent=SourceReference(kind="comment", id="parent"),
        payload={"kind": "reply", "id": "new", "content": "new"},
    )
    records = normalizer.records(
        [reply],
        "group",
        now,
        known_records={comment.key: committed[1]},
    )
    assert len(records) == 1
    assert records[0].source_parent_identity == committed[1].source_identity
    assert records[0].source_root_identity == committed[0].source_identity
    with pytest.raises(AudreError, match="different entity or target"):
        normalizer.records([reply], "other", now, known_records={comment.key: committed[1]})


def test_ordered_duplicate_observations_merge_without_losing_unseen_fields(
    discussion_entity: Entity,
) -> None:
    """Later explicit text wins while omitted nested author fields remain intact."""
    now = datetime(2026, 11, 28, tzinfo=UTC)
    first = SourceItem(
        kind="post",
        id="one",
        observed_at=now,
        payload={
            "kind": "post",
            "id": "one",
            "content": "first",
            "author": {"name": "A", "url": "https://example.test/a"},
        },
    )
    later = SourceItem(
        kind="post",
        id="one",
        observed_at=now + timedelta(seconds=1),
        payload={"kind": "post", "id": "one", "content": "edited", "author": {"name": "B"}},
    )
    result = RecordNormalizer(discussion_entity).records([later, first, later], "group", now)
    assert len(result) == 1
    assert result[0].payload["content"] == "edited"
    assert result[0].payload["author"] == {"name": "B", "url": "https://example.test/a"}
    assert result[0].retrieved_at == later.observed_at


def test_unavailable_reference_uses_node_identity_without_guessing_parent_depth(
    discussion_entity: Entity,
) -> None:
    """A source comment reference is stable even when its own ancestor is inaccessible."""
    now = datetime(2026, 11, 28, tzinfo=UTC)
    reply = SourceItem(
        kind="reply",
        id="child",
        parent=SourceReference(kind="comment", id="missing"),
        root=SourceReference(kind="post", id="root"),
        parent_unavailable_reason="removed",
        parent_verified_at=now,
        payload={"kind": "reply", "id": "child", "content": "observed child"},
    )
    discussion_entity.identity.fields = ["kind", "id"]
    with pytest.raises(ConfigurationError, match="unavailable ancestor fields"):
        RecordNormalizer(discussion_entity).records([reply], "group", now)
    discussion_entity.identity.fields = ["node_type", "id"]
    properties = discussion_entity.payload_schema["properties"]
    assert isinstance(properties, dict)
    properties["node_type"] = {"enum": ["post", "comment"]}
    record = RecordNormalizer(discussion_entity).records([reply], "group", now)[0]
    assert record.source_parent_identity == '["group","comment","missing"]'
    assert record.source_root_identity == '["group","post","root"]'
    assert record.parent_unavailable_reason == "removed"
    assert record.payload["node_type"] == "comment" and record.payload["kind"] == "reply"


def test_timestamp_precision_refinement_does_not_erase_finer_context(
    discussion_entity: Entity,
) -> None:
    """A coarse feed observation can merge with the same source second without inventing precision."""
    now = datetime(2026, 11, 28, tzinfo=UTC)
    coarse = SourceItem(
        kind="post",
        id="root",
        posted_at=now,
        posted_precision="second",
        observed_at=now,
        payload={"id": "root", "kind": "post", "content": "initial"},
    )
    precise = coarse.model_copy(
        update={
            "posted_at": now + timedelta(microseconds=400000),
            "posted_precision": "exact",
            "observed_at": now + timedelta(seconds=1),
            "payload": coarse.payload | {"content": "full"},
        }
    )
    later = coarse.model_copy(
        update={
            "observed_at": now + timedelta(seconds=2),
            "payload": coarse.payload | {"content": "updated"},
        }
    )
    normalizer = RecordNormalizer(discussion_entity)
    record = normalizer.records([coarse, precise, later], "group", now)[0]
    assert record.source_posted_at == precise.posted_at
    assert record.payload["content"] == "updated"
    conflicting = precise.model_copy(update={"posted_at": now + timedelta(microseconds=700000)})
    with pytest.raises(AudreError, match="creation timestamp"):
        normalizer.records([precise, conflicting], "group", now)
