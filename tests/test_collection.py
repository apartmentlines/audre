"""Verify source hierarchy, configured identity, omission and bounded time windows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from audre.config.entities import EntityLoader
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.contracts import Entity
from audre.domain.errors import AudreError
from audre.sites.collection import CollectionBounds, RecordNormalizer, SourceItem, SourceReference


@pytest.fixture
def discussion_entity(tmp_path: Path) -> Entity:
    """Use the installed starter schema and identity rules without site-specific storage."""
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
    assert records[0].payload == post.payload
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


def test_collection_window_overlap_and_limits() -> None:
    """First-run bounds and overlapping incremental cutoffs retain exact timestamp ties."""
    now = datetime(2026, 11, 28, tzinfo=UTC)
    bounds = CollectionBounds()
    assert bounds.cutoff(now, None) == now - timedelta(days=7)
    assert bounds.cutoff(now, now - timedelta(days=1)) == now - timedelta(days=2)
    with pytest.raises(ValidationError):
        CollectionBounds(max_posts_per_target=0)
    with pytest.raises(ValidationError):
        CollectionBounds(max_scrolls_per_target=-1)
    with pytest.raises(ValueError, match="timezone"):
        bounds.cutoff(now.replace(tzinfo=None), None)
