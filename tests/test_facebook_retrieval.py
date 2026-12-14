"""Verify coupled Facebook sampling, complete discussions and late failure through headless pages."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Route, TimeoutError as BrowserTimeout
from audre.browser.errors import BrowserTransportError
from audre.domain.interfaces import CollectionBrowserOperations
from audre.sites.discussion import DiscussionResult, IndividualUnavailable
from pydantic import JsonValue

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserSession, BrowserWorker
from audre.config.entities import EntityLoader, IdentityResolver
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.contracts import CollectedRecord, Event, JsonObject
from audre.domain.errors import AudreError
from audre.domain.retrieval import ActivityCompletion, FacebookRetrievalSettings, FeedTracking
from audre.sites.facebook import Facebook
from audre.sites.facebook_retrieval import FacebookRetrieval
from audre.sites.retrieval import TargetReadContext
from audre.sites.traversal import CollectionAttempt
from .test_facebook_data import comment
from .test_facebook_feeds import FacebookFeedPackets
from .metadata_support import MetadataFixture


class FacebookRetrievalFixture:
    """Serve new and old discussions, cross-pass duplicates and source-confirmed exclusions."""

    target: str = "https://www.facebook.com/groups/123/"
    now: datetime = datetime(2026, 11, 28, 12, tzinfo=UTC)

    def __init__(self) -> None:
        self.mode: str = "normal"
        self.activity_opens: int = 0
        self.discussions: dict[str, int] = {}
        self.events: list[Event] = []
        self.post_dates: dict[str, datetime] = {
            "10": self.now - timedelta(days=1),
            "20": self.now - timedelta(days=1, hours=1),
            "30": self.now - timedelta(days=1, hours=2),
            "50": self.now - timedelta(days=1, hours=3),
            "40": self.now - timedelta(days=27),
        }

    def lookup(
        self, entity: str, target: str, identities: Sequence[str]
    ) -> dict[str, CollectedRecord]:
        """Supply empty committed history; every selected discussion is read through the browser."""
        del entity, identities, target
        return {}

    def story(self, identifier: str, *, full: bool = False) -> JsonObject:
        """Keep the same source post date across feed fragments and complete discussion views."""
        instant = self.post_dates[identifier]
        if self.mode == "window-boundary" and identifier == "20":
            instant = self.now - timedelta(days=27)
        source = FacebookFeedPackets.story(identifier, int(instant.timestamp()))
        changed = self.mode == "changed" and identifier == "10" and self.activity_opens > 1
        feedback: JsonObject = {
            "id": f"feedback:{identifier}",
            "total_comment_count": 3 if changed else 2,
        }
        if full:
            first, reply = identifier + "100", identifier + "101"
            ancestor = comment(first)
            ancestor["created_time"] = int((instant + timedelta(minutes=1)).timestamp())
            child = comment(reply, first, 1)
            child["created_time"] = int((instant + timedelta(minutes=2)).timestamp())
            comments: list[JsonValue] = [ancestor, child]
            if changed:
                comments.append(comment(identifier + "102", reply, 2))
            feedback["comments"] = comments
        source["feedback"] = feedback
        return source

    def route(self, route: Route) -> None:
        """Keep all source reads and UI controls inside an isolated fixture origin."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.facebook.com":
            route.abort()
            return
        auth = '<button aria-label="Account">Account</button>'
        if location.path.endswith("/about"):
            route.fulfill(content_type="text/html", body=MetadataFixture.facebook_html())
            return
        if "/posts/" in location.path:
            identifier = location.path.rstrip("/").rsplit("/", 1)[-1]
            self.discussions[identifier] = self.discussions.get(identifier, 0) + 1
            if self.mode == "unavailable" and identifier == "20":
                route.fulfill(
                    content_type="text/html",
                    body=auth + "<main>This content isn't available right now</main>",
                )
                return
            body = (
                auth
                + f'<main><a href="{self.target}posts/{identifier}/">Post</a><button role="button">All comments</button><div role="article">Source discussion</div>'
            )
            if self.mode == "stalled" and identifier == "30":
                body += '<button role="button">View 1 reply</button>'
            body += (
                "</main>"
                + f'<script type="application/json">{json.dumps(self.story(identifier, full=True))}</script>'
            )
        else:
            activity = parse_qs(location.query).get("sorting_setting") == ["RECENT_ACTIVITY"]
            if activity:
                self.activity_opens += 1
            mode = "RECENT_ACTIVITY" if activity else "CHRONOLOGICAL"
            header = FacebookFeedPackets.header(mode)
            if self.mode == "mode-loss" and activity and self.activity_opens > 1:
                header["title"] = {"text": "Top posts"}
            identifiers = (
                (
                    ["20", "10"]
                    if self.mode in {"short", "truncated", "feed-stalled"}
                    else ["20", "10", "20", "30", "50"]
                )
                if activity
                else ["10", "40"]
            )
            if self.mode == "empty":
                identifiers = []
            if self.mode == "reversals" and not activity:
                identifiers = ["10", "20", "30"]
            source = [FacebookFeedPackets.base(header)]
            source.extend(
                FacebookFeedPackets.edge(index, self.story(identifier))
                for index, identifier in enumerate(identifiers, 1)
            )
            terminal = self.mode == "empty" or (activity and self.mode == "short")
            has_next = not terminal and not (activity and self.mode == "truncated")
            source.append(FacebookFeedPackets.info("source-page", has_next))
            if self.mode == "reversals" and not activity:
                source.extend(
                    [
                        FacebookFeedPackets.base(self.story("50")),
                        FacebookFeedPackets.edge(1, self.story("40")),
                        FacebookFeedPackets.info("second-page"),
                    ]
                )
            text = (
                "No posts yet"
                if self.mode == "empty"
                else "No more posts" if terminal else "Source posts"
            )
            body = auth + f'<main><div role="feed"><p>{text}</p></div></main>'
            body += "".join(
                f'<script type="application/json">{json.dumps(packet)}</script>'
                for packet in source
            )
        route.fulfill(content_type="text/html", body="<html><body>" + body + "</body></html>")

    def collector(
        self, browser: BrowserSession, tracking: FeedTracking | None = None
    ) -> FacebookRetrieval:
        """Use actual entity schemas and source identity rules with a fixed attempt boundary."""
        entity = EntityLoader(PathResolver().resolve().paths.config_dir).load("facebook_groups")
        return FacebookRetrieval(
            Facebook(),
            self.target,
            FacebookRetrievalSettings(recent_activity_posts=3),
            TargetReadContext(
                entity=entity,
                browser=browser,
                identities=IdentityResolver(),
                history=self,
                attempt=CollectionAttempt(self.now),
                tracking=(
                    {(entity.name, "facebook", self.target): {"posts": tracking}}
                    if tracking is not None
                    else {}
                ),
                check=lambda: None,
                emit=self.events.append,
            ),
        )

    def reset(self, mode: str) -> None:
        """Start independent source cases without reusing collection state or evidence."""
        self.mode = mode
        self.activity_opens = 0
        self.discussions.clear()
        self.events.clear()


@pytest.mark.browser
@pytest.mark.parametrize("failures_before_success", [2, 3])
def test_discussion_recovery_retains_completed_records_and_discards_failed_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failures_before_success: int,
) -> None:
    """Timeout then transport failure on B retries B alone and opens a fresh page before success."""
    Initializer().initialize()
    fixture = FacebookRetrievalFixture()
    original = FacebookRetrieval.read_discussion
    failures = 0
    launch = BrowserSession.launch

    def routed_launch(session: BrowserSession) -> None:
        launch(session)
        session.owned_page().context.route("**/*", fixture.route)

    monkeypatch.setattr(BrowserSession, "launch", routed_launch)

    def read(
        collector: FacebookRetrieval,
        identifier: str,
        browser: CollectionBrowserOperations,
    ) -> DiscussionResult:
        nonlocal failures
        result = original(collector, identifier, browser)
        if identifier == "20" and failures < failures_before_success:
            failures += 1
            assert len(collector.accumulator.items) == 3
            if failures == 1:
                raise BrowserTimeout("Controlled incomplete discussion")
            raise BrowserTransportError("NS_ERROR_NET_RESET")
        return result

    monkeypatch.setattr(FacebookRetrieval, "read_discussion", read)
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "recovery", PacingPolicy("fast")) as browser:
            original_page = browser.owned_page()
            original_context = original_page.context
            collector = fixture.collector(browser)
            result = collector.collect()
            assert len(result.records) == 9
            assert fixture.discussions == {"10": 1, "20": failures_before_success + 1, "30": 1}
            assert collector.deadline.read_retries == 2
            assert collector.deadline.browser_restarts == failures_before_success - 2
            assert (browser.owned_page().context is original_context) == (
                failures_before_success == 2
            )
            assert len(browser.owned_page().context.pages) == 1
            assert original_page.is_closed() and browser.owned_page() is not original_page
            retries = [
                event for event in fixture.events if event.operation == "collection.read.retry"
            ]
            assert [event.details["recovery"] for event in retries] == (
                [
                    "fresh_page",
                    "fresh_page",
                ]
                + (["browser_restart"] if failures_before_success == 3 else [])
            )


@pytest.mark.browser
def test_unavailable_refresh_preserves_completed_discussion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep completed New Posts data while discarding an unavailable activity refresh."""
    Initializer().initialize()
    fixture = FacebookRetrievalFixture()
    fixture.reset("changed")
    original = FacebookRetrieval.read_discussion

    def read(
        collector: FacebookRetrieval,
        identifier: str,
        browser: CollectionBrowserOperations,
    ) -> DiscussionResult:
        result = original(collector, identifier, browser)
        if identifier == "10" and fixture.activity_opens > 1:
            raise IndividualUnavailable(identifier, "unavailable")
        return result

    monkeypatch.setattr(FacebookRetrieval, "read_discussion", read)
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "unavailable-late", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            collector = fixture.collector(browser)
            result = collector.collect()
            assert {str(record.payload["id"]) for record in result.records} == {
                "10",
                "10100",
                "10101",
                "20",
                "20100",
                "20101",
                "30",
                "30100",
                "30101",
            }
            assert "10" in collector.expanded
            assert collector.unavailable == {}
            counts = collector.accumulator.progress_counts()
            assert (counts["records"], counts["posts"], counts["comments"], counts["replies"]) == (
                9,
                3,
                3,
                3,
            )
            assert result.completion.exclusions == []
            warnings = [
                event
                for event in fixture.events
                if event.operation == "collection.discussion.refresh_unavailable"
            ]
            assert len(warnings) == 1 and warnings[0].details["source_id"] == "10"


@pytest.mark.browser
def test_new_posts_keeps_reversals_within_and_across_pages(tmp_path: Path) -> None:
    """Replay the observed 38, 19, 20 and next-page 22 seconds through discussion extraction."""
    Initializer().initialize()
    fixture = FacebookRetrievalFixture()
    fixture.mode = "reversals"
    minute = fixture.now - timedelta(days=1)
    identifiers = ("10", "20", "30", "50")
    for identifier, second in zip(identifiers, (38, 19, 20, 22), strict=True):
        fixture.post_dates[identifier] = minute.replace(second=second)
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-order", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            posts = fixture.collector(browser).posts()
            assert posts.reason == "cutoff_reached"
            assert posts.boundary_timestamp == fixture.post_dates["40"]
            assert [item.created_at for item in posts.observations] == [
                fixture.post_dates[key] for key in identifiers
            ]
            assert fixture.discussions == dict.fromkeys(identifiers, 1)


@pytest.mark.browser
def test_facebook_activity_stops_at_the_post_window_before_expanding_old_threads(
    tmp_path: Path,
) -> None:
    """A source post before the initial cutoff ends the additional activity sample."""
    Initializer().initialize()
    fixture = FacebookRetrievalFixture()
    fixture.mode = "window-boundary"
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-window", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            result = fixture.collector(browser).collect()
            assert fixture.discussions == {"10": 1}
            assert all(
                record.source_posted_at is not None
                and record.source_posted_at >= fixture.now - timedelta(days=3)
                for record in result.records
                if record.payload["kind"] == "post"
            )
            activity = result.completion.passes[1]
            assert isinstance(activity, ActivityCompletion)
            assert activity.reason == "window_reached"
            assert activity.source_identities == []


@pytest.mark.browser
def test_facebook_activity_uses_the_committed_posts_overlap_window(tmp_path: Path) -> None:
    """A post eligible initially is excluded after the successful-run overlap advances."""
    Initializer().initialize()
    fixture = FacebookRetrievalFixture()
    fixture.post_dates["20"] = fixture.now - timedelta(days=2)
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-incremental", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            initial = fixture.collector(browser).collect()
            assert "20" in fixture.discussions
            assert initial.completion.passes[1].cutoff == fixture.now - timedelta(days=3)
            fixture.reset("normal")
            prior = fixture.now - timedelta(hours=2)
            incremental = fixture.collector(
                browser, FeedTracking(last_completed_run=prior, publication_id=1)
            ).collect()
            posts, activity = incremental.completion.passes
            assert posts.cutoff == activity.cutoff == prior - timedelta(hours=24)
            assert fixture.discussions == {"10": 1}
            assert isinstance(activity, ActivityCompletion)
            assert activity.reason == "window_reached" and activity.source_identities == []


@pytest.mark.browser
def test_facebook_coupled_collection_counts_overlap_and_refreshes_new_comment_evidence(
    tmp_path: Path,
) -> None:
    """Eligible activity roots are complete, overlap occupies its slot, and new signals refresh it."""
    Initializer().initialize()
    fixture = FacebookRetrievalFixture()
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            result = fixture.collector(browser).collect()
            records = {record.payload["id"]: record for record in result.records}
            assert len(records) == 9
            assert fixture.discussions == {"10": 1, "20": 1, "30": 1}
            assert records["20101"].source_parent_identity == records["20100"].source_identity
            assert records["20100"].source_posted_at == fixture.post_dates["20"] + timedelta(
                minutes=1
            )
            activity = result.completion.passes[1]
            assert isinstance(activity, ActivityCompletion)
            assert activity.source_identities == [
                records[key].source_identity for key in ("20", "10", "30")
            ]
            fixture.reset("changed")
            changed = fixture.collector(browser).collect()
            assert fixture.discussions == {"10": 2, "20": 1, "30": 1}
            assert any(record.payload["id"] == "10102" for record in changed.records)


@pytest.mark.browser
def test_facebook_coupled_collection_distinguishes_exhaustion_exclusions_and_late_failures(
    tmp_path: Path,
) -> None:
    """Only true exhaustion or the sample count succeeds, and second-pass errors return no result."""
    Initializer().initialize()
    fixture = FacebookRetrievalFixture()
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            for mode, message in (
                ("mode-loss", "sorting mode"),
                ("truncated", "before verified coverage"),
                ("stalled", "three completed loads"),
                ("feed-stalled", "three completed loads"),
            ):
                fixture.reset(mode)
                with pytest.raises(AudreError, match=message):
                    fixture.collector(browser).collect()
                assert [
                    event.details["pass"]
                    for event in fixture.events
                    if event.operation == "collection.pass.completed"
                ] == ["metadata", "posts"]
            fixture.reset("short")
            short = fixture.collector(browser).collect().completion.passes[1]
            assert isinstance(short, ActivityCompletion)
            assert short.reason == "feed_exhausted" and len(short.source_identities) == 2
            fixture.reset("unavailable")
            excluded = fixture.collector(browser).collect()
            assert len(excluded.records) == 6 and len(excluded.completion.exclusions) == 1
            sample = excluded.completion.passes[1]
            assert isinstance(sample, ActivityCompletion) and len(sample.source_identities) == 3
            assert sample.source_identities[0] == excluded.completion.exclusions[0].source_identity
            fixture.reset("empty")
            empty = fixture.collector(browser).collect()
            assert empty.records == []
            assert all(item.reason == "feed_exhausted" for item in empty.completion.passes)
