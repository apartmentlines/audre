"""Verify dashboard HTTP behavior, validated navigation and unavailable-result states."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from audre.config.settings import WebSettings
from audre.domain.contracts import PresentationBinding
from audre.presentation.registry import PresentationRegistry
from audre.storage.database import Database
from audre.web.app import create_app
from .browse_support import BrowseFixture
from .test_analytics import FailingDiscussion, FailingReadingClassification
from .test_web import Links


@pytest.fixture
def data(database: Database) -> BrowseFixture:
    """Start with one known post, one reply and verified empty-feed evidence."""
    data = BrowseFixture(database)
    data.publish(
        [
            data.record("root", posted=data.now - timedelta(days=1)),
            data.record("child", kind="reply", posted=data.now, parent=data.identity("root")),
        ],
        empty_target="empty",
    )
    return data


def test_analytics_route_labels_and_navigation(data: BrowseFixture) -> None:
    """The dashboard has explicit time semantics, accessible chart tables and preserved filters."""
    app = create_app(data.database, data.entities)
    client = app.test_client()
    response = client.get(
        "/analytics?entity=discussion&target=one&since=2026-01-09&until=2026-01-11",
        base_url="http://127.0.0.1:8001",
    )
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    for label in (
        "Source posted over time",
        "Mean comments per post",
        "Median comments per post",
        "Activity data table",
        "Discussion-size data table",
        "Latest successful publication",
        "all currently stored comment/reply descendants",
        "All-time collection",
        "2 selected records",
    ):
        assert label in body
    assert '<svg class="activity-chart"' in body and '<svg class="distribution-chart"' in body
    assert "<script" not in body and response.headers["Cache-Control"] == "no-store"
    assert "2026-01-09 00:00:00 UTC" in body and "2026-01-11 00:00:00 UTC" in body
    links = Links(body)
    record_url = next(
        value
        for value in links.links
        if value.startswith("/entities/discussion?") and "target=one" in value
    )
    assert "since=" in record_url and "until=" in record_url and "bucket=" not in record_url
    records = client.get(record_url, base_url="http://127.0.0.1:8001")
    links = Links(records.get_data(as_text=True))
    analytics = next(
        value
        for value in links.links
        if urlsplit(value).path == "/analytics"
        and parse_qs(urlsplit(value).query).get("entity") == ["discussion"]
    )
    assert "target=one" in analytics and "page_size=" not in analytics and "order=" not in analytics
    first = client.get(
        "/analytics?entity=discussion&time_field=first_published",
        base_url="http://127.0.0.1:8001",
    )
    assert b"First collected (first publication) over time" in first.data
    precise = client.get(
        "/analytics?entity=discussion&since=2026-01-09T00:00:00.123456Z&until=2026-01-10T00:00:01Z",
        base_url="http://127.0.0.1:8001",
    )
    assert b"2026-01-09 00:00:00.123456 UTC" in precise.data


@pytest.mark.parametrize(
    "query",
    [
        "bucket=hour",
        "time_field=retrieved",
        "order=asc",
        "page_size=10",
        "cursor=bad",
        "since=invalid",
        "since=2026-01-10T00:00:00",
        "since=2026-01-11&until=2026-01-10",
        "bucket=day&bucket=month",
        "feed_cursor=bad",
    ],
)
def test_analytics_invalid_filters_have_corrective_form(data: BrowseFixture, query: str) -> None:
    """Malformed or meaningless filters fail safely with ordinary HTML correction controls."""
    response = (
        create_app(data.database, data.entities)
        .test_client()
        .get(
            f"/analytics?entity=discussion&{query}",
            base_url="http://127.0.0.1:8001",
        )
    )
    assert response.status_code == 400 and b"Apply corrected filters" in response.data


def test_bucket_and_response_limits_offer_coarser_controls(data: BrowseFixture) -> None:
    """Oversized chart ranges and HTML responses have an actionable non-scripted recovery."""
    client = create_app(
        data.database, data.entities, WebSettings(max_response_bytes=65536)
    ).test_client()
    response = client.get(
        "/analytics?entity=discussion&since=2020-01-01&until=2026-01-01&bucket=day",
        base_url="http://127.0.0.1:8001",
    )
    assert response.status_code == 400 and b"coarser bucket" in response.data
    response = client.get(
        "/analytics?entity=discussion&since=2024-01-01&until=2026-01-01&bucket=day",
        base_url="http://127.0.0.1:8001",
    )
    assert (
        response.status_code == 413
        and b"Monthly" in response.data
        and b"Apply corrected filters" in response.data
    )


def test_analytics_generic_empty_and_provider_failure_states(data: BrowseFixture) -> None:
    """Unavailable calculations leave generic records/date evidence visible and do not invent zero averages."""
    data.entity.presentation = None
    client = create_app(data.database, data.entities).test_client()
    generic = client.get("/analytics?entity=discussion", base_url="http://127.0.0.1:8001")
    assert generic.status_code == 200 and b"No source analytics provider selected" in generic.data
    assert b"Discussion statistics are not available" in generic.data
    assert (
        client.get("/analytics?entity=missing", base_url="http://127.0.0.1:8001").status_code == 404
    )
    data.publish([data.record("failure", content="fail-classification-secret", posted=data.now)])
    registry = PresentationRegistry.builtins()
    registry.analytics.register("failure", FailingDiscussion("failure", "3"))
    data.entity.presentation = PresentationBinding(analytics="failure")
    failed = (
        create_app(data.database, data.entities, registry=registry)
        .test_client()
        .get(
            "/analytics?entity=discussion",
            base_url="http://127.0.0.1:8001",
        )
    )
    assert failed.status_code == 200 and b"3 selected records" in failed.data
    assert (
        b"Source classification unavailable" in failed.data
        and b"fail-classification-secret" not in failed.data
    )
    assert b'class="chart-series posts"' not in failed.data
    empty = client.get(
        "/analytics?entity=discussion&target=empty", base_url="http://127.0.0.1:8001"
    )
    assert (
        empty.status_code == 200
        and b"No known dates to plot" in empty.data
        and b"Verified feed boundaries" in empty.data
    )


def test_custom_metric_failure_does_not_render_a_partial_value(data: BrowseFixture) -> None:
    """Optional metric definitions remain understandable when their complete calculation fails."""
    data.publish([data.record("failure", content="fail-classification-secret", posted=data.now)])
    registry = PresentationRegistry.builtins()
    registry.analytics.register("failure", FailingReadingClassification())
    data.entity.presentation = PresentationBinding(analytics="failure")
    response = (
        create_app(data.database, data.entities, registry=registry)
        .test_client()
        .get("/analytics?entity=discussion", base_url="http://127.0.0.1:8001")
    )
    assert response.status_code == 200 and b"3 selected records" in response.data
    assert b"Additional source metrics unavailable" in response.data
    assert b"Observed reading total" in response.data and b"Not available" in response.data
    assert b'class="metric-value"' not in response.data


def test_global_dashboard_and_entity_shortcuts(database: Database) -> None:
    """Aggregate sources once, preserve unknown records, and link shortcuts to the shared page."""
    from audre.analytics.contracts import AnalyticsRequest
    from audre.analytics.service import AnalyticsService
    from .web_support import WebShowcase

    showcase = WebShowcase(database)
    showcase.entities["reddit_subreddits"].presentation = None
    service = AnalyticsService(
        database, showcase.entities, showcase.app.extensions["audre"].registry
    )
    result = service.query(AnalyticsRequest())
    assert (result.records, result.posts, result.comments, result.unclassified) == (78, 4, 72, 2)
    assert result.discussion and result.discussion.posts == 4 and result.discussion.comments == 72
    assert result.discussion.mean == 18 and result.discussion.median == 6
    assert result.unknown_source_dates == 3
    assert sum(bucket.records for bucket in result.series) == 75
    scoped = service.query(AnalyticsRequest(entity="reddit_subreddits"))
    assert (scoped.records, scoped.posts, scoped.comments, scoped.unclassified) == (1, 1, 0, 0)
    dated = service.query(AnalyticsRequest(since=showcase.data.now))
    assert dated.records == 74
    client = showcase.app.test_client()
    response = client.get("/analytics", base_url="http://127.0.0.1:8001")
    assert response.status_code == 200
    assert b"78 selected records" in response.data and b"All entities" in response.data
    response = client.get(
        "/entities/reddit_subreddits/analytics?bucket=week", base_url="http://127.0.0.1:8001"
    )
    assert response.status_code == 302
    assert response.location and response.location.startswith("/analytics?")
    assert "entity=reddit_subreddits" in response.location and "bucket=week" in response.location
    response = client.get(response.location, base_url="http://127.0.0.1:8001")
    assert response.status_code == 200 and b"1 selected records" in response.data


def test_global_feed_cursor_includes_entity(
    data: BrowseFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Identical site/target/feed keys in different entities must both survive pagination."""
    from audre.analytics.contracts import AnalyticsRequest
    from audre.analytics.freshness import FreshnessQueries
    from audre.analytics.service import AnalyticsService

    second = BrowseFixture(data.database)
    second.entity.name = "second"
    second.entities = {"second": second.entity}
    second.publish([], empty_target="empty")
    service = AnalyticsService(data.database, data.entities | second.entities)
    monkeypatch.setattr(FreshnessQueries, "PAGE_SIZE", 1)
    first = service.query(AnalyticsRequest())
    assert first.next_feed_cursor and len(first.feeds) == 1
    following = service.query(AnalyticsRequest(), feed_cursor=first.next_feed_cursor)
    assert len(following.feeds) == 1 and following.next_feed_cursor is None
    assert {first.feeds[0].entity, following.feeds[0].entity} == {"discussion", "second"}
