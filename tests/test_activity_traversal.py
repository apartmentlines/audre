"""Verify the post-window and count bounds of the Facebook activity refresh sample."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from audre.domain.errors import AudreError
from audre.domain.retrieval import FacebookRetrievalSettings, FeedTracking
from audre.sites.traversal import ActivityTraversal, FeedEntry, SourceWindow


class ActivityFixture:
    """Provide the actual initial and incremental window policies with exact source dates."""

    now: datetime = datetime(2026, 12, 4, 12, tzinfo=UTC)

    @classmethod
    def selection(cls, *, incremental: bool = False, limit: int = 25) -> ActivityTraversal:
        tracking = (
            FeedTracking(last_completed_run=cls.now - timedelta(hours=1), publication_id=1)
            if incremental
            else FeedTracking()
        )
        return ActivityTraversal(
            SourceWindow(cls.now, FacebookRetrievalSettings(), tracking), limit
        )

    @classmethod
    def entry(cls, identifier: str, hours: float) -> FeedEntry:
        return FeedEntry(source_identity=identifier, created_at=cls.now - timedelta(hours=hours))


@pytest.mark.parametrize("incremental,hours", [(False, 72), (True, 25)])
def test_activity_stops_at_the_window_and_includes_its_exact_boundary(
    incremental: bool, hours: int
) -> None:
    selection = ActivityFixture.selection(incremental=incremental)
    selection.observe(
        [
            ActivityFixture.entry("recent", 1),
            ActivityFixture.entry("boundary", hours),
            ActivityFixture.entry("old", hours + 0.001),
            ActivityFixture.entry("later-in-feed", 2),
        ]
    )
    result = selection.completion()
    assert result.reason == "window_reached"
    assert result.source_identities == ["recent", "boundary"]
    assert result.cutoff == ActivityFixture.now - timedelta(hours=hours)
    assert result.boundary_timestamp is not None and result.boundary_timestamp < result.cutoff


def test_activity_count_is_a_maximum_of_distinct_eligible_posts() -> None:
    selection = ActivityFixture.selection(limit=2)
    selection.observe(
        [
            ActivityFixture.entry("future", -1),
            ActivityFixture.entry("one", 20),
            ActivityFixture.entry("one", 20),
            ActivityFixture.entry("two", 3),
            ActivityFixture.entry("old", 100),
        ]
    )
    result = selection.completion()
    assert result.reason == "activity_count_reached"
    assert result.source_identities == ["one", "two"]
    assert result.boundary_timestamp is None


def test_activity_supports_unordered_dates_and_true_short_or_empty_feeds() -> None:
    selection = ActivityFixture.selection()
    selection.observe([ActivityFixture.entry("older", 20), ActivityFixture.entry("newer", 2)])
    with pytest.raises(AudreError, match="incomplete"):
        selection.completion()
    selection.observe([], exhausted=True)
    assert selection.completion().source_identities == ["older", "newer"]
    assert selection.completion().reason == "feed_exhausted"
    empty = ActivityFixture.selection()
    empty.observe([], exhausted=True)
    assert empty.completion().source_identities == []
    with pytest.raises(AudreError, match="already complete"):
        empty.observe([])


def test_activity_rejects_unknown_or_conflicting_source_post_dates() -> None:
    selection = ActivityFixture.selection()
    with pytest.raises(AudreError, match="timestamp"):
        selection.observe([FeedEntry(source_identity="undated")])
    selection.observe([ActivityFixture.entry("one", 3)])
    with pytest.raises(AudreError, match="contradictory"):
        selection.observe([ActivityFixture.entry("one", 4)])
