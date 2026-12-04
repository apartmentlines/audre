"""Verify analytics parity, authorization and bounded coverage continuations."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from audre.analytics.observations import AnalyticsObservations, AnalyticsQuery
from audre.analytics.service import AnalyticsService
from audre.domain.browse import BrowseError
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database
from .browse_support import BrowseFixture


def test_analytics_matches_local_unknown_dates_and_empty_scopes(
    database: Database, tmp_path: Path
) -> None:
    """Remote output uses the local dashboard for counts, classifications and missing-date semantics."""
    fixture = BrowseFixture(database)
    fixture.publish(
        [
            fixture.record("post", posted=fixture.now),
            fixture.record(
                "comment", kind="comment", parent=fixture.identity("post"), posted=fixture.now
            ),
            fixture.record("unknown"),
        ],
        empty_target="empty",
    )
    reader = AnalyticsObservations(database, tmp_path)
    for request in (
        AnalyticsQuery(entity="discussion"),
        AnalyticsQuery(entity="discussion", target="empty"),
        AnalyticsQuery(
            entity="discussion", since=fixture.now, until=fixture.now + timedelta(days=1)
        ),
    ):
        remote = reader.query(request, allowed_entities=frozenset({"discussion"}))
        local = AnalyticsService(database).query(request.analytics_request())
        assert remote == local
    assert reader.query(AnalyticsQuery(entity="discussion")).unknown_source_dates == 1
    with pytest.raises(ConfigurationError, match="access denied"):
        reader.query(AnalyticsQuery(entity="hidden"), allowed_entities=frozenset({"discussion"}))
    with pytest.raises(ValidationError):
        AnalyticsQuery.model_validate({"target": "one"})


def test_analytics_coverage_cursor_grants_and_concurrent_publications(
    database: Database, tmp_path: Path
) -> None:
    """Drain coverage with scoped tokens and reject changed accounts, grants, data or selection."""
    fixture = BrowseFixture(database)
    for index in range(101):
        fixture.publish([], empty_target=f"target-{index:03}")
    reader = AnalyticsObservations(database, tmp_path)
    request = AnalyticsQuery(entity="discussion")
    allowed = frozenset({"discussion"})
    first = reader.query(request, allowed_entities=allowed, principal="alice")
    assert len(first.feeds) == 100 and first.next_feed_cursor is not None
    following = request.model_copy(update={"feed_cursor": first.next_feed_cursor})
    second = reader.query(following, allowed_entities=allowed, principal="alice")
    assert len(second.feeds) == 1 and second.next_feed_cursor is None
    assert len({feed.target for feed in first.feeds + second.feeds}) == 101
    for grants, principal in ((allowed, "bob"), (frozenset({"discussion", "other"}), "alice")):
        with pytest.raises(ConfigurationError, match="permissions"):
            reader.query(following, allowed_entities=grants, principal=principal)
    with pytest.raises(ConfigurationError, match="query"):
        reader.query(
            following.model_copy(update={"target": "target-001"}),
            allowed_entities=allowed,
            principal="alice",
        )
    fixture.publish([], empty_target="new")
    with pytest.raises(BrowseError, match="Data changed"):
        reader.query(following, allowed_entities=allowed, principal="alice")
