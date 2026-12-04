"""Compare scoped collection inspection with existing stored-data readers."""

from __future__ import annotations

import pytest

from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.entity_queries import EntityQuery
from audre.domain.errors import ConfigurationError
from audre.storage.collection_observations import CollectionObservations
from audre.storage.data import DataService
from audre.storage.database import Database
from .test_retrieval_tracking import TrackingFixture


def test_inventory_summary_parity_empty_entities_and_grants(database: Database) -> None:
    """Counts agree with local inspection and empty scopes retain distinct freshness evidence."""
    Initializer().initialize()
    reader = CollectionObservations(database, PathResolver().resolve().paths.config_dir)
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection(empty=True))
    request = EntityQuery(include_summary=True, page_size=1)
    allowed = frozenset({"discussion", "reddit_subreddits"})
    first = reader.entities(request, allowed_entities=allowed, principal="alice")
    assert [item.entity for item in first.entities] == ["discussion"]
    summary = first.entities[0].collection
    assert summary is not None
    expected = DataService(database).show("discussion")
    assert summary.counts == expected.counts
    assert summary.last_collection_at == expected.last_collection_at
    assert summary.first_published_at is None and summary.latest_publication is not None
    second = reader.entities(
        request.model_copy(update={"cursor": first.next_cursor}),
        allowed_entities=allowed,
        principal="alice",
    )
    empty = second.entities[0]
    assert empty.entity == "reddit_subreddits" and empty.records == 0
    assert empty.configured and not empty.stored
    assert empty.collection is not None and empty.collection.latest_publication is None
    assert empty.collection.counts.records == empty.collection.counts.feed_checkpoints == 0
    assert second.next_cursor is None
    assert reader.entities(EntityQuery(entity="discussion")).entities[0].collection is None
    for grants, principal in ((allowed, "bob"), (frozenset({"discussion"}), "alice")):
        with pytest.raises(ConfigurationError, match="permissions"):
            reader.entities(
                request.model_copy(update={"cursor": first.next_cursor}),
                allowed_entities=grants,
                principal=principal,
            )
    with pytest.raises(ConfigurationError, match="access denied"):
        reader.entities(EntityQuery(entity="facebook_groups"), allowed_entities=allowed)


def test_collection_summary_record_counts_and_optional_cost(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Record and metadata counts share the local implementation; opt-out skips summaries."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    reader = CollectionObservations(database)
    result = reader.entities(EntityQuery(entity="discussion", include_summary=True))
    measured = result.entities[0].collection
    assert measured is not None
    expected = DataService(database).show("discussion")
    assert measured.counts == expected.counts
    assert measured.first_published_at == expected.first_published_at
    assert measured.last_retrieved_at == expected.last_retrieved_at
    assert result.entities[0].records == 2

    def unexpected(*args: object) -> None:
        del args
        raise AssertionError("Unrequested summary")

    monkeypatch.setattr(reader, "summary", unexpected)
    assert reader.entities(EntityQuery(entity="discussion")).entities[0].records == 2
