"""Verify sanitized live source shapes, explicit absence, and strict target metadata failures."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import cast

import pytest
from playwright.sync_api import Route
from pydantic import JsonValue, ValidationError

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.config.initialize import Initializer
from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError
from audre.domain.targets import TargetMetadata
from audre.sites.facebook import Facebook
from audre.sites.facebook_data import FacebookTarget
from audre.sites.facebook_metadata import FacebookMetadata
from audre.sites.reddit_data import RedditTarget
from audre.sites.reddit_metadata import RedditMetadata
from audre.sites.traversal import TargetDeadline
from .metadata_support import MetadataFixture
from .test_facebook_retrieval import FacebookRetrievalFixture
from .test_reddit_retrieval import RedditRetrievalFixture

NOW = datetime(2026, 11, 30, tzinfo=UTC)
FACEBOOK = "https://www.facebook.com/groups/123/"
REDDIT = "https://www.reddit.com/r/fixture/"


class MetadataSource:
    """Expose mutation points in captured source shapes without reproducing parser logic."""

    def __init__(self, site: str) -> None:
        self.site: str = site
        self.document: JsonObject = MetadataFixture.document(site)

    def fields(self) -> JsonObject:
        """Return raw fields used for date/count source corruption tests."""
        data = cast(JsonObject, self.document["data"])
        if self.site == "reddit":
            return data
        group = cast(JsonObject, data["group"])
        cards = cast(list[JsonObject], group["about_feed_units"])
        return cast(JsonObject, cards[1]["group"])

    def parse(self) -> TargetMetadata:
        """Invoke the site's public offline parser on a fresh source observation."""
        if self.site == "reddit":
            return RedditMetadata.parse(self.document, RedditTarget(REDDIT), NOW)
        return FacebookMetadata.parse(
            [json.dumps(self.document)], FacebookTarget(FACEBOOK), FACEBOOK + "about", NOW
        )


@pytest.mark.parametrize("site,count", [("facebook", 63038), ("reddit", 76045)])
def test_captured_metadata_has_exact_counts_and_source_times(site: str, count: int) -> None:
    """Full source counts and epochs survive normalization without rounded UI substitutions."""
    metadata = MetadataSource(site).parse()
    assert metadata.name == "Example community"
    assert metadata.member_count == count
    assert metadata.source_created_at is not None
    assert metadata.source_created_at.tzinfo == UTC
    assert metadata.observed_at == NOW
    assert metadata.description == (
        "" if site == "facebook" else "A community for fixture discussions."
    )


@pytest.mark.parametrize("site,field", [("facebook", "created_time"), ("reddit", "created_utc")])
@pytest.mark.parametrize("value", ["yesterday", True, float("inf"), 1e100, 10**1000])
def test_invalid_creation_date_is_fatal(site: str, field: str, value: JsonValue) -> None:
    """Malformed dates fail even though storage preserves an already known creation date."""
    source = MetadataSource(site)
    source.fields()[field] = value
    with pytest.raises(AudreError, match="source_created_at"):
        source.parse()


@pytest.mark.parametrize(
    "site,date,count",
    [
        ("facebook", "created_time", "group_total_members_info_text"),
        ("reddit", "created_utc", "subscribers"),
    ],
)
def test_explicit_unavailable_fields_differ_from_missing_fields(
    site: str, date: str, count: str
) -> None:
    """Explicit source null is known unavailability; removed fields indicate a broken source contract."""
    source = MetadataSource(site)
    source.fields().update({date: None, count: None})
    metadata = source.parse()
    assert metadata.source_created_at is None and metadata.member_count is None
    del source.fields()[date]
    with pytest.raises(AudreError, match="missing"):
        source.parse()


@pytest.mark.parametrize(
    "value",
    [
        "63.0K total members",
        "63,03 total members",
        "63,038 weekly active users",
        "-1 total members",
    ],
)
def test_facebook_requires_exact_total_members(value: str) -> None:
    """Rounded counts, malformed grouping and different metrics cannot enter membership history."""
    source = MetadataSource("facebook")
    source.fields()["group_total_members_info_text"] = value
    with pytest.raises(AudreError, match="member_count"):
        source.parse()


@pytest.mark.parametrize("site", ["facebook", "reddit"])
def test_descriptions_and_names_allow_explicit_unavailability_but_not_missing_keys(
    site: str,
) -> None:
    """Nullable text is deliberate source evidence rather than a default for broken extraction."""
    source = MetadataSource(site)
    data = cast(JsonObject, source.document["data"])
    if site == "reddit":
        name, description = data, data
        name_key, description_key = "title", "public_description"
    else:
        name = cast(JsonObject, data["header"])
        group = cast(JsonObject, data["group"])
        cards = cast(list[JsonObject], group["about_feed_units"])
        description = cast(JsonObject, cards[0]["group"])
        name_key, description_key = "name", "description_with_entities"
    name[name_key], description[description_key] = None, None
    metadata = source.parse()
    assert metadata.name is None and metadata.description is None
    del description[description_key]
    with pytest.raises(AudreError, match="missing"):
        source.parse()


def test_source_identity_and_facebook_alias_resolution() -> None:
    """A named source URL resolves once while mismatched numeric IDs and cards fail."""
    source = MetadataSource("facebook")
    alias = "https://www.facebook.com/groups/example/"
    metadata = FacebookMetadata.parse(
        [json.dumps(source.document)], FacebookTarget(alias), alias + "about", NOW
    )
    assert metadata.target == FACEBOOK
    with pytest.raises(AudreError, match="identity"):
        FacebookMetadata.parse(
            [json.dumps(source.document)],
            FacebookTarget(FACEBOOK.replace("123", "456")),
            FACEBOOK + "about",
            NOW,
        )
    source.fields()["id"] = "456"
    with pytest.raises(AudreError, match="identity"):
        source.parse()
    reddit = MetadataSource("reddit")
    reddit.fields()["display_name"] = "another"
    with pytest.raises(AudreError, match="identity"):
        reddit.parse()


def test_metadata_requires_explicit_fields_and_typed_measurements() -> None:
    """Missing field observations cannot be manufactured by contract defaults."""
    metadata = MetadataSource("reddit").parse().model_dump()
    for field in ("name", "description", "source_created_at", "member_count"):
        with pytest.raises(ValidationError):
            TargetMetadata.model_validate(
                {key: value for key, value in metadata.items() if key != field}
            )
    for value in (-1, True, "100"):
        with pytest.raises(ValidationError):
            TargetMetadata.model_validate(metadata | {"member_count": value})


@pytest.mark.browser
def test_browser_metadata_readers_use_captured_source_shapes(tmp_path: Path) -> None:
    """Real browser extraction consumes embedded Facebook JSON and Reddit's JSON document offline."""
    visited: list[str] = []

    def route(request: Route) -> None:
        visited.append(request.request.url)
        if request.request.url == FACEBOOK + "about":
            request.fulfill(content_type="text/html", body=MetadataFixture.facebook_html())
        elif request.request.url == REDDIT:
            request.fulfill(
                content_type="text/html",
                body='<shreddit-app user-logged-in="true">Account</shreddit-app>',
            )
        elif request.request.url == REDDIT + "about.json":
            request.fulfill(
                content_type="application/json", body=json.dumps(MetadataFixture.document("reddit"))
            )
        else:
            request.abort()

    with BrowserWorker() as worker:
        with worker.session(tmp_path / "metadata", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", route)
            facebook = FacebookMetadata.read(
                browser, Facebook(), FacebookTarget(FACEBOOK), TargetDeadline(60)
            )
            reddit = RedditMetadata.read(browser, RedditTarget(REDDIT), TargetDeadline(60))
    assert facebook.member_count == 63038 and reddit.member_count == 76045
    assert [url for url in visited if not url.endswith("favicon.ico")] == [
        FACEBOOK + "about",
        REDDIT + "about.json",
    ]


@pytest.mark.browser
@pytest.mark.parametrize("site", ["facebook", "reddit"])
def test_metadata_failure_prevents_feed_collection_and_reports_the_failed_field(
    tmp_path: Path, site: str
) -> None:
    """A broken creation date stops the actual collector before any discussion/feed requests."""
    Initializer().initialize()
    fixture = FacebookRetrievalFixture() if site == "facebook" else RedditRetrievalFixture()
    source = MetadataSource(site)
    source.fields()["created_time" if site == "facebook" else "created_utc"] = "broken date"
    visited: list[str] = []

    def route(request: Route) -> None:
        url = request.request.url
        visited.append(url)
        if url == FACEBOOK + "about":
            request.fulfill(
                content_type="text/html",
                body='<button aria-label="Account">Account</button><h1>Example</h1>'
                + f'<script type="application/json">{json.dumps(source.document)}</script>',
            )
        elif url == REDDIT + "about.json":
            request.fulfill(content_type="application/json", body=json.dumps(source.document))
        elif url == REDDIT:
            request.fulfill(
                content_type="text/html",
                body='<shreddit-app user-logged-in="true">Account</shreddit-app>',
            )
        else:
            request.abort()

    with BrowserWorker() as worker:
        with worker.session(tmp_path / site, PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", route)
            with pytest.raises(AudreError, match="source_created_at"):
                fixture.collector(browser).collect()
    assert all(
        url in {FACEBOOK + "about", REDDIT, REDDIT + "about.json"} or url.endswith("favicon.ico")
        for url in visited
    )
    failure = next(event for event in fixture.events if event.operation == "collection.incomplete")
    assert failure.details["pass"] == "metadata"
    assert "source_created_at" in str(failure.details["reason"])
    assert failure.details["commit_outcome"] == "not_published"
