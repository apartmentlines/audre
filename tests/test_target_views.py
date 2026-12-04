"""Verify target readers against real publications, missing metadata and hostile text."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete

from audre.domain.browse import BrowseError
from audre.domain.target_views import TargetSelection
from audre.storage.database import Database
from audre.storage.target_queries import TargetQueries
from audre.storage.tables import FeedTrackingRow, TargetResolutionRow
from audre.web.app import create_app
from audre.web.charts import Charts
from .browse_support import BrowseFixture
from .test_retrieval_tracking import NOW, TrackingFixture
from .test_web import Links


def test_web_history_pages_do_not_change_current_metadata(database: Database) -> None:
    """Follow generated older-history links while retaining the latest target summary."""
    fixture = TrackingFixture(database)
    for index in range(102):
        collection = fixture.collection(run_start=NOW + timedelta(minutes=index), empty=True)
        collection.completion.metadata.member_count = index
        fixture.publish(collection)
    client = create_app(database, {"discussion": fixture.entity}).test_client()
    response = client.get(
        "/entities/discussion/target",
        query_string={"target": fixture.scope.target},
        base_url="http://localhost:8001",
    )
    assert response.status_code == 200 and "100 observations on this page" in response.text
    older = next(link for link in Links(response.text).links if "before=" in link)
    response = client.get(older, base_url="http://localhost:8001")
    assert response.status_code == 200 and "2 observations on this page" in response.text
    assert "<dt>Subscribers</dt><dd>101</dd>" in response.text
    assert not any("before=" in link for link in Links(response.text).links)


@pytest.mark.parametrize("count", [None, 0])
def test_single_membership_observation_chart(database: Database, count: int | None) -> None:
    """A zero is a visible plotted observation; unavailable membership has no invented point."""
    fixture = TrackingFixture(database)
    collection = fixture.collection(empty=True)
    collection.completion.metadata.member_count = count
    fixture.publish(collection)
    service = TargetQueries(database)
    info = service.detail("discussion", fixture.scope.target)
    with database.read() as session:
        chart = Charts.membership(service.history(session, info))
    if count is None:
        assert chart is None
    else:
        assert chart is not None and chart.lines[0].dots == ((332, 210),)


def test_target_inventory_search_paging_and_missing_metadata(database: Database) -> None:
    """Metadata-only and record-only targets remain discoverable, with entity-scoped search."""
    fixture = TrackingFixture(database, community="alpha")
    collection = fixture.collection(empty=True)
    collection.completion.metadata.name = "A 100% community"
    fixture.publish(collection)
    with database.transaction() as session:
        session.execute(delete(FeedTrackingRow))
        session.execute(delete(TargetResolutionRow))
    raw = BrowseFixture(database)
    raw.publish([raw.record("a", target="z-record-only")])
    other = TrackingFixture(database, entity="other", community="hidden")
    other.publish(other.collection(empty=True))
    service = TargetQueries(database)
    first = service.listing(TargetSelection(entity="discussion", limit=1))
    assert first.targets[0].name == "A 100% community"
    assert first.targets[0].count_label == "Subscribers"
    assert first.next_after == fixture.scope.target
    second = service.listing(TargetSelection(entity="discussion", limit=1, after=first.next_after))
    assert second.next_after is None
    assert second.targets[0].target == "z-record-only"
    assert second.targets[0].last_observed_at is None
    found = service.listing(TargetSelection(entity="discussion", search="100%"))
    assert [info.target for info in found.targets] == [fixture.scope.target]
    assert not service.listing(TargetSelection(entity="discussion", search="100_")).targets
    assert not service.listing(TargetSelection(entity="discussion", search="hidden")).targets
    with database.read() as session:
        choices = TargetQueries.choices(session, "discussion", search="COMMUNITY")
        assert choices.names == {fixture.scope.target: "A 100% community"}
    with pytest.raises(BrowseError, match="Entity not found"):
        service.listing(TargetSelection(entity="absent"))
    assert (
        not TargetQueries(database, ["configured"])
        .listing(TargetSelection(entity="configured"))
        .targets
    )


def test_latest_count_and_history_use_observation_time_and_keep_nulls(database: Database) -> None:
    """Late publications and identical timestamps cannot reorder latest measurement selection."""
    fixture = TrackingFixture(database)
    for hours, count in ((0, 0), (3, 10), (1, None), (3, None), (2, 10)):
        collection = fixture.collection(run_start=NOW + timedelta(hours=hours), empty=True)
        collection.completion.metadata.member_count = count
        collection.completion.metadata.source_created_at = NOW - timedelta(days=100)
        fixture.publish(collection)
    service = TargetQueries(database)
    info = service.detail("discussion", fixture.scope.target.rstrip("/"))
    assert info.target == fixture.scope.target
    assert info.member_count is None
    assert info.member_count_observed_at == NOW + timedelta(hours=3)
    assert info.source_created_at == NOW - timedelta(days=100)
    with database.read() as session:
        first = service.history(session, info, limit=2)
        second = service.history(session, info, before=first.next_before, limit=2)
        third = service.history(session, info, before=second.next_before, limit=2)
        assert [
            point.member_count for page in (first, second, third) for point in page.observations
        ] == [None, 10, 10, None, 0]
        assert third.next_before is None
        chart = Charts.membership(service.history(session, info))
        assert chart is not None and len(chart.lines) == 2
        assert chart.lines[0].dots == ((64.0, 210.0),)
        assert chart.lines[1].dots == ((421.33, 42.0), (600.0, 42.0))
        for before in (
            "bad",
            "2026-01-01|1",
            "2026-01-01T00:00:00Z|0",
            "2026-01-01T00:00:00Z|99999999999999999999999",
        ):
            with pytest.raises(BrowseError, match="history boundary"):
                service.history(session, info, before=before)
    with pytest.raises(BrowseError, match="Target not found"):
        service.detail("discussion", "unknown")


def test_web_target_navigation_names_history_and_escaping(database: Database) -> None:
    """Generated target links preserve entity scope, escape source text and expose exact history."""
    fixture = TrackingFixture(database)
    collection = fixture.collection()
    collection.completion.metadata.name = "<script>Community</script>"
    collection.completion.metadata.description = "<img src=x onerror=alert(1)>\nSecond line"
    collection.completion.metadata.member_count = 0
    fixture.publish(collection)
    client = create_app(database, {"discussion": fixture.entity}).test_client()
    origin = "http://localhost:8001"
    listing = client.get("/entities/discussion/targets?search=Community", base_url=origin)
    assert listing.status_code == 200 and "0 subscribers" in listing.text
    assert (
        "&lt;script&gt;Community&lt;/script&gt;" in listing.text and "<script>" not in listing.text
    )
    detail = client.get(
        "/entities/discussion/target",
        query_string={"target": fixture.scope.target},
        base_url=origin,
    )
    assert detail.status_code == 200
    assert "Subscribers over time" in detail.text and "Community created" in detail.text
    assert "&lt;img" in detail.text and "<img" not in detail.text
    assert 'class="chart-series records"' in detail.text
    assert (
        "View records" in detail.text
        and "View analytics" in detail.text
        and "Open source" in detail.text
    )
    for path in (
        "/entities/discussion",
        "/analytics?entity=discussion",
        "/entities/discussion/records/1",
    ):
        response = client.get(path, base_url=origin)
        assert response.status_code == 200
        assert "&lt;script&gt;Community&lt;/script&gt;" in response.text
    for path in (
        "/entities/discussion/targets?limit=0",
        "/entities/discussion/targets?search=a&search=b",
        "/entities/discussion/target?target=x&before=bad",
    ):
        assert client.get(path, base_url=origin).status_code in {400, 404}
    assert (
        client.get("/entities/discussion/target?target=missing", base_url=origin).status_code == 404
    )
    assert client.get("/entities/missing/targets", base_url=origin).status_code == 404


def test_record_only_target_details_and_unsafe_source_links(database: Database) -> None:
    """An old or generic record remains browsable without inventing metadata or source URLs."""
    fixture = BrowseFixture(database)
    fixture.publish([fixture.record("a", target="javascript:alert(1)")])
    client = create_app(database, fixture.entities).test_client()
    response = client.get(
        "/entities/discussion/target",
        query_string={"target": "javascript:alert(1)"},
        base_url="http://localhost:8001",
    )
    assert response.status_code == 200
    assert "Target metadata has not been recorded" in response.text
    assert "No membership observations" in response.text
    assert 'href="javascript:' not in response.text
