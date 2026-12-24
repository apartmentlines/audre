"""Exercise coupled Reddit collection, source recovery and failure with real headless pages."""

from __future__ import annotations

from typing import override

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from threading import Event as Cancellation
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Page, Route

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserSession, BrowserWorker
from audre.browser.rate_limits import SiteCooldown
from audre.browser.traffic import BrowserTraffic
from audre.config.rate_limits import RateLimitPolicy
from audre.config.entities import EntityLoader, IdentityResolver
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.contracts import CollectedRecord, Event
from audre.domain.errors import AudreError
from audre.domain.retrieval import FeedCompletion, RedditRetrievalSettings
from audre.sites.reddit import Reddit
from audre.sites.reddit_retrieval import RedditRetrieval
from audre.sites.retrieval import TargetReadContext
from audre.sites.traversal import CollectionAttempt
from .test_rate_limits import FakeTime
from .metadata_support import MetadataFixture


class RedditRetrievalFixture:
    """Serve a moving comments feed, old discussion roots, and precise nested source times."""

    target: str = "https://www.reddit.com/r/fixture/"
    now: datetime = datetime(2026, 11, 28, 12, tzinfo=UTC)

    def __init__(self) -> None:
        self.mode: str = "success"
        self.visited: list[str] = []
        self.comments_visits: int = 0
        self.records: dict[str, CollectedRecord] = {}
        self.events: list[Event] = []
        self.comment_page: Page | None = None
        self.removed_pending: bool = False
        self.bodyless: set[str] = set()

    def lookup(
        self, entity: str, target: str, identities: Sequence[str]
    ) -> dict[str, CollectedRecord]:
        """Expose only exact same-scope committed records to the collector."""
        return {
            key: self.records[key]
            for key in identities
            if key in self.records
            and self.records[key].entity == entity
            and self.records[key].target == target
        }

    @staticmethod
    def post(identifier: str, created: str) -> str:
        """Build an observed post with a source timestamp and complete text."""
        return (
            f'<shreddit-post id="t3_{identifier}" subreddit-prefixed-name="r/fixture" '
            + f'permalink="/r/fixture/comments/{identifier}/title/" post-title="Title {identifier}" '
            + f'created-timestamp="{created}"><div slot="text-body">Post body</div></shreddit-post>'
        )

    def feed_comment(self, identifier: str, root: str, parent: str | None, created: str) -> str:
        """Represent legacy source timestamps and explicit parent evidence when available."""
        parent_attribute = f' data-parent-fullname="{parent}"' if parent is not None else ""
        body = "" if identifier in self.bodyless else f'<div class="md">Comment {identifier}</div>'
        return (
            f'<div class="thing comment" data-fullname="t1_{identifier}" data-subreddit="fixture" '
            + f'{parent_attribute} data-permalink="/r/fixture/comments/{root}/title/{identifier}/">'
            + f'<div class="entry"><p class="tagline"><time datetime="{created}">Time</time></p>'
            + f"{body}</div></div>"
        )

    @staticmethod
    def discussion_comment(identifier: str, root: str, parent: str, created: str) -> str:
        """Separate explicit parent identity from visual indentation in the discussion."""
        depth = 0 if parent.startswith("t3_") else 1
        return (
            f'<shreddit-comment thingid="t1_{identifier}" postid="t3_{root}" depth="{depth}" '
            + f'parentid="{parent}" permalink="/r/fixture/comments/{root}/title/{identifier}/" created="{created}">'
            + f'<div slot="comment">Comment {identifier}</div></shreddit-comment>'
        )

    def route(self, route: Route) -> None:
        """Fulfill all normal browser navigation locally; fixture source bodies never reach the network."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.reddit.com":
            route.abort()
            return
        self.visited.append(location.path + ("?" + location.query if location.query else ""))
        auth = '<shreddit-app user-logged-in="true">Account</shreddit-app>'
        if MetadataFixture.reddit_route(route):
            return
        if location.path.endswith("/new/"):
            body = auth + self.posts_feed()
        elif location.path.endswith("/comments/"):
            self.comments_visits += 1
            self.comment_page = route.request.frame.page
            if self.mode == "disappeared" and self.comments_visits > 1:
                route.fulfill(status=302, headers={"Location": self.target + "new/"})
                return
            body = '<body class="listing-page loggedin"><form method="post" action="/logout" hidden></form><div id="siteTable">'
            if self.mode == "empty":
                body += '<p class="noresults">No comments</p>'
            elif location.query and self.mode == "terminal-empty":
                body += (
                    '<p id="noresults" class="error">there doesn\'t seem to be anything here</p>'
                )
            elif location.query:
                body += self.feed_comment("c", "old", "t1_a", "2026-11-26T12:00:00Z")
                body += self.feed_comment("d", "other", "t3_other", "2026-11-25T12:00:00Z")
                if self.mode not in {"truncated", "terminal"}:
                    body += self.feed_comment("boundary", "old", "t3_old", "2026-11-20T12:00:00Z")
            else:
                parent = "t3_old" if self.mode == "deleted" else "t1_a"
                body += self.feed_comment("b", "old", parent, "2026-11-28T11:00:00Z")
                if self.mode != "deleted-ancestor":
                    body += self.feed_comment("a", "old", "t3_old", "2026-11-27T12:00:00Z")
            if location.query and self.mode == "terminal":
                body += (
                    '<div class="nav-buttons"><span class="nextprev">view more: '
                    + '<span class="prev-button"><a href="/r/fixture/comments/?count=27&amp;before=t1_c" '
                    + 'rel="nofollow prev">‹ prev</a></span></span></div>'
                )
            body += "</div>"
            if not location.query and self.mode != "empty":
                body += '<span class="next-button"><a href="/r/fixture/comments/?count=25&amp;after=t1_a">next</a></span>'
            body += "</body>"
        else:
            root = "other" if "/other/" in location.path else "old"
            if self.mode == "return_lost" and self.comment_page is not None:
                self.comment_page.evaluate("url => {location.href = url}", self.target + "new/")
            if self.mode == "success" and self.comment_page is not None:
                self.removed_pending |= (
                    self.comment_page.evaluate(
                        "() => {const item=document.querySelector('[data-fullname=t1_a]'); if(!item)return false; item.remove(); return true;}"
                    )
                    is True
                )
            if self.mode == "deleted" and root == "old":
                route.fulfill(
                    content_type="text/html",
                    body=auth
                    + "<main>This post was deleted by the person who originally posted it</main>",
                )
                return
            body = auth + self.post(root, "2026-11-01T12:00:00Z")
            body += '<shreddit-comments-sort-dropdown path="/svc/comments?sort=new"></shreddit-comments-sort-dropdown>'
            body += f'<shreddit-comment-tree post-id="t3_{root}">'
            if root == "old":
                body += (
                    '<shreddit-comment thingid="t1_a" depth="0" is-comment-deleted></shreddit-comment>'
                    if self.mode == "deleted-ancestor"
                    else self.discussion_comment("a", root, "t3_old", "2026-11-27T12:00:00Z")
                )
                body += self.discussion_comment("b", root, "t1_a", "2026-11-28T11:00:00.123Z")
                body += self.discussion_comment("c", root, "t1_a", "2026-11-26T12:00:00Z")
                body += self.discussion_comment("future", root, "t1_b", "2026-11-29T12:00:00Z")
            else:
                body += self.discussion_comment("d", root, "t3_other", "2026-11-25T12:00:00Z")
            body += "</shreddit-comment-tree>"
        route.fulfill(
            content_type="text/html",
            body=(
                "<html><head><style>shreddit-feed,shreddit-post,shreddit-comment-tree,shreddit-comment {display:block}</style></head>"
                + body
                + "</html>"
            ),
        )

    def posts_feed(self) -> str:
        """Build an empty, cutoff-bounded, or scroll-driven synthetic posts feed."""
        body = '<shreddit-feed reload-url="/svc/shreddit/community-more-posts/new/?name=fixture">'
        if self.mode == "empty":
            body += '<p class="noresults">No posts</p>'
        elif self.mode == "scroll":
            body += self.post("new", "2026-11-27T09:00:00Z")
            body += '<faceplate-partial src="/svc/shreddit/community-more-posts/new/?after=first"></faceplate-partial>'
        else:
            body += self.post("new", "2026-11-27T09:00:00Z") + self.post(
                "boundary", "2026-11-20T12:00:00Z"
            )
        body += "</shreddit-feed>"
        if self.mode == "scroll":
            boundary = self.post("boundary", "2026-11-20T12:00:00Z")
            body += '<div id="spacer" style="height:4800px"></div><script>'
            body += (
                'addEventListener("scroll",()=>{if(document.getElementById("spacer") && '
                + "scrollY + innerHeight >= document.documentElement.scrollHeight - 50){"
                + f'document.querySelector("shreddit-feed").innerHTML={boundary!r};'
                + 'document.getElementById("spacer").remove();}});</script>'
            )
        return body

    def collector(self, browser: BrowserSession) -> RedditRetrieval:
        """Use actual entity identity/schema rules with a read-only history capability."""
        entity = EntityLoader(PathResolver().resolve().paths.config_dir).load("reddit_subreddits")
        context = TargetReadContext(
            entity=entity,
            browser=browser,
            identities=IdentityResolver(),
            history=self,
            attempt=CollectionAttempt(self.now),
            tracking={},
            check=lambda: None,
            emit=self.events.append,
        )
        return RedditRetrieval(Reddit(), self.target, RedditRetrievalSettings(), context)


class RedditPostBodyFixture(RedditRetrievalFixture):
    """Omit a known post's body only in the feed, without a truncation control."""

    def __init__(self) -> None:
        super().__init__()
        self.omit_body: bool = False

    @override
    def route(self, route: Route) -> None:
        """Require a fresh discussion read to distinguish omitted text from an actual edit."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.reddit.com" or not (
            location.path.endswith("/new/") or location.path.startswith("/r/fixture/comments/new/")
        ):
            super().route(route)
            return
        self.visited.append(location.path)
        post = self.post("new", "2026-11-27T09:00:00Z")
        if location.path == "/r/fixture/new/":
            if self.omit_body:
                post = post.replace('<div slot="text-body">Post body</div>', "")
            body = (
                '<shreddit-feed reload-url="/svc/shreddit/community-more-posts/new/?name=fixture">'
                + post
                + self.post("boundary", "2026-11-20T12:00:00Z")
                + "</shreddit-feed>"
            )
        else:
            body = (
                post.replace("Post body", "Edited full post body")
                + '<shreddit-comments-sort-dropdown path="/svc/comments?sort=new"></shreddit-comments-sort-dropdown>'
                + '<shreddit-comment-tree post-id="t3_new"></shreddit-comment-tree>'
            )
        route.fulfill(
            content_type="text/html",
            body=(
                "<style>shreddit-feed,shreddit-post,shreddit-comment-tree{display:block}</style>"
                + '<shreddit-app user-logged-in="true">Account</shreddit-app>'
                + body
            ),
        )


class RedditPermalinkFixture(RedditRetrievalFixture):
    """Expose a feed item only at its permalink and an ancestor at a separate source parent link."""

    @override
    def feed_comment(self, identifier: str, root: str, parent: str | None, created: str) -> str:
        """Require independent parent proof for the source item absent from the main thread."""
        return super().feed_comment(
            identifier, root, None if identifier == "b" else parent, created
        )

    @override
    def route(self, route: Route) -> None:
        """Keep all reads synthetic while making each context navigation materially necessary."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.reddit.com" or "/comments/old/" not in location.path:
            super().route(route)
            return
        self.visited.append(location.path + "?" + location.query)
        if "/comment/b/" in location.path:
            body = (
                '<shreddit-comment thingid="t1_b" postid="t3_old" depth="2" parentid="t1_hidden" '
                + 'parent-permalink="/r/fixture/comments/old/comment/hidden/" '
                + 'permalink="/r/fixture/comments/old/comment/b/" created="2026-11-28T11:00:00Z">'
                + (
                    "<p>Comment removed by Reddit</p>"
                    if self.mode == "removed-context"
                    else (
                        "" if self.mode == "unexplained" else '<div slot="comment">Comment b</div>'
                    )
                )
                + "</shreddit-comment>"
            )
        elif "/comment/hidden/" in location.path:
            body = (
                ""
                if self.mode == "orphan-context"
                else self.discussion_comment("hidden", "old", "t1_a", "2026-11-27T13:00:00Z")
            )
        else:
            body = self.discussion_comment("a", "old", "t3_old", "2026-11-27T12:00:00Z")
            body += self.discussion_comment("c", "old", "t1_a", "2026-11-26T12:00:00Z")
        focused = (
            self.mode in {"focused-context", "orphan-context"} and "/comment/" in location.path
        )
        focus = location.path.rstrip("/").rsplit("/", 1)[-1]
        tree = (
            f'<shreddit-comment-tree thingid="t1_{focus}" permalink="/r/fixture/comments/old/title/">'
            if focused and body
            else '<shreddit-comments-sort-dropdown path="/svc/comments?sort=new"></shreddit-comments-sort-dropdown>'
            + '<shreddit-comment-tree post-id="t3_old">'
        )
        route.fulfill(
            content_type="text/html",
            body=(
                "<style>shreddit-post,shreddit-comment-tree,shreddit-comment{display:block}</style>"
                + '<shreddit-app user-logged-in="true">Account</shreddit-app>'
                + self.post("old", "2026-11-01T12:00:00Z")
                + tree
                + body
                + "</shreddit-comment-tree>"
            ),
        )


@pytest.mark.browser
@pytest.mark.parametrize("mode", ["focused-context", "orphan-context"])
def test_reddit_focused_feed_context_recovers_parent_or_warns_and_discards(
    tmp_path: Path, mode: str
) -> None:
    """Follow source parent links before excluding an orphan from records and checkpoints."""
    Initializer().initialize()
    fixture = RedditPermalinkFixture()
    fixture.mode = mode
    with BrowserWorker() as worker:
        with worker.session(tmp_path / mode, PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            result = fixture.collector(browser).collect()
    records = {record.payload["id"]: record for record in result.records}
    assert "t1_a" in records and "t1_c" in records and "t1_d" in records
    assert "/r/fixture/comments/old/comment/hidden/?sort=new" in fixture.visited
    warnings = [
        event for event in fixture.events if event.operation == "collection.individual.discarded"
    ]
    comments = next(item for item in result.completion.passes if item.pass_name == "comments")
    assert isinstance(comments, FeedCompletion)
    if mode == "focused-context":
        assert records["t1_b"].source_parent_identity == records["t1_hidden"].source_identity
        assert not warnings
    else:
        assert "t1_b" not in records and "t1_hidden" not in records
        assert len(warnings) == 1 and warnings[0].severity == "warning"
        assert warnings[0].details["source_id"] == "t1_b"
        assert warnings[0].details["parent_id"] == "t1_hidden"
        assert warnings[0].details["reason"] == "unresolved_parent"
        assert comments.newest_timestamp == datetime(2026, 11, 27, 12, tzinfo=UTC)
        assert len(result.completion.exclusions) == 1
        assert result.completion.exclusions[0].reason == "unresolved_parent"
        assert result.completion.exclusions[0].source_identity not in {
            item.source_identity for item in comments.observations
        }


@pytest.mark.browser
def test_reddit_repeat_resolves_omitted_post_body_without_erasing_or_freezing_content(
    tmp_path: Path,
) -> None:
    """A title-only feed card must fetch the current body even when its post is committed."""
    Initializer().initialize()
    fixture = RedditPostBodyFixture()
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit-post-body", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            first = fixture.collector(browser).collect()
            fixture.records = {record.source_identity: record for record in first.records}
            original = next(record for record in first.records if record.payload["id"] == "t3_new")
            assert original.payload["content"] == "Title new\n\nPost body"
            fixture.omit_body = True
            fixture.visited.clear()
            repeated = fixture.collector(browser).collect()
            post = next(record for record in repeated.records if record.payload["id"] == "t3_new")
            assert post.source_identity == original.source_identity
            assert post.payload["content"] == "Title new\n\nEdited full post body"
            assert fixture.visited.count("/r/fixture/comments/new/") == 1


@pytest.mark.browser
def test_coupled_reddit_rate_limits_preserve_completed_threads_and_unread_cursor(
    tmp_path: Path,
) -> None:
    """Resume a throttled second root without redoing the first pass, root or comment pages."""
    Initializer().initialize()
    fixture = RedditRetrievalFixture()
    clock = FakeTime()
    circuit = SiteCooldown(
        tmp_path,
        "reddit",
        RateLimitPolicy(initial_cooldown_seconds=2, jitter_fraction=0),
        Cancellation(),
        clock=clock.clock,
        waiter=clock.wait,
    )
    failures = 0

    def route(route: Route) -> None:
        nonlocal failures
        if "/comments/other/" in urlsplit(route.request.url).path and failures < 2:
            failures += 1
            route.fulfill(status=429, body="")
            return
        fixture.route(route)

    with BrowserWorker() as worker:
        browser = worker.session(tmp_path / "recover", PacingPolicy("fast"))
        traffic = BrowserTraffic(circuit, "reddit.com")
        browser.traffic = traffic
        with browser:
            browser.owned_page().context.route("**/*", route)
            collector = fixture.collector(browser)
            collector.deadline.clock = clock.clock
            collector.deadline.started = clock.now
            traffic.pause = lambda: collector.context.attempt.site_cooldown("reddit")
            result = collector.collect()
            assert failures == 2
            assert len(result.records) == 8
            assert len(result.completion.passes) == 2
            assert result.completion.run_start == fixture.now
            assert set(collector.expanded) == {"t3_old", "t3_other"}
            assert collector.deadline.excluded == 6
            assert fixture.visited.count("/r/fixture/new/") == 1
            assert fixture.visited.count("/r/fixture/comments/old/?sort=new") == 1
            assert fixture.visited.count("/r/fixture/comments/other/?sort=new") == 1
            assert fixture.visited.count("/r/fixture/comments/") == 1
            assert fixture.visited.count("/r/fixture/comments/?count=25&after=t1_a") == 1
            assert fixture.removed_pending


@pytest.mark.browser
@pytest.mark.parametrize("failed_reads", [3, 8])
@pytest.mark.parametrize("failed_unit", ["discussion", "comments"])
def test_shared_recovery_restarts_reddit_without_replaying_completed_threads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed_reads: int,
    failed_unit: str,
) -> None:
    """Rebind closed feed pages and restore the saved listing cursor after a discussion restart."""
    Initializer().initialize()
    fixture = RedditRetrievalFixture()
    launch = BrowserSession.launch
    failures = 0

    def route(request: Route) -> None:
        nonlocal failures
        location = urlsplit(request.request.url)
        selected = (
            "/comments/other/" in location.path
            if failed_unit == "discussion"
            else location.path == "/r/fixture/comments/" and bool(location.query)
        )
        if selected and failures < failed_reads:
            failures += 1
            request.fulfill(status=500, body="")
        else:
            fixture.route(request)

    def routed_launch(session: BrowserSession) -> None:
        launch(session)
        fixture.comment_page = None
        session.owned_page().context.route("**/*", route)

    monkeypatch.setattr(BrowserSession, "launch", routed_launch)
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit-shared-recovery", PacingPolicy("fast")) as browser:
            collector = fixture.collector(browser)
            result = collector.collect()
            assert failures == failed_reads and len(result.records) == 8
            assert set(collector.expanded) == {"t3_old", "t3_other"}
            assert fixture.visited.count("/r/fixture/new/") == 1
            assert fixture.visited.count("/r/fixture/comments/old/?sort=new") == 1
            assert fixture.visited.count("/r/fixture/comments/other/?sort=new") == 1
            assert fixture.visited.count("/r/fixture/comments/?count=25&after=t1_a") == (
                2 if failed_unit == "discussion" else 1
            )
            assert result.completion.run_start == fixture.now
            assert (
                collector.deadline.read_retries + collector.deadline.browser_restarts
                == failed_reads
            )
            assert len(browser.owned_page().context.pages) == 1


@pytest.mark.browser
@pytest.mark.parametrize("mode", ["success", "removed-context", "deleted", "unexplained"])
def test_bodyless_reddit_feed_items_require_readable_content_or_explicit_exclusion(
    tmp_path: Path,
    mode: str,
) -> None:
    """A confirmed unavailable item cannot advance a timestamp, while unexplained absence fails."""
    Initializer().initialize()
    fixture = RedditRetrievalFixture() if mode == "deleted" else RedditPermalinkFixture()
    fixture.mode = mode
    fixture.bodyless = {"b"}
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit-bodyless", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            collector = fixture.collector(browser)
            if mode == "unexplained":
                with pytest.raises(AudreError, match="unresolved ancestry or unreadable"):
                    collector.collect()
                return
            result = collector.collect()
            records = {record.payload["id"]: record for record in result.records}
            comments = next(p for p in result.completion.passes if p.pass_name == "comments")
            assert isinstance(comments, FeedCompletion)
            if mode == "success":
                assert records["t1_b"].payload["content"] == "Comment b"
                assert comments.newest_timestamp == datetime(2026, 11, 28, 11, tzinfo=UTC)
            else:
                assert "t1_b" not in records
                assert comments.newest_timestamp == datetime(2026, 11, 27, 12, tzinfo=UTC)
                proof = collector.comment_exclusions
                assert any(
                    e.reason == ("deleted" if mode == "deleted" else "removed")
                    for e in proof.values()
                )
                assert set(proof).isdisjoint(o.source_identity for o in comments.observations)


@pytest.mark.browser
@pytest.mark.parametrize("mode", ["success", "removed-context"])
def test_reddit_feed_permalink_resolves_missing_context_without_repeating_whole_thread(
    tmp_path: Path, mode: str
) -> None:
    """Retain readable feed content with exact parents, including an explicit removed permalink body."""
    Initializer().initialize()
    fixture = RedditPermalinkFixture()
    fixture.mode = mode
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit-context", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            result = fixture.collector(browser).collect()
            records = {record.payload["id"]: record for record in result.records}
            assert records["t1_b"].payload["content"] == "Comment b"
            assert records["t1_b"].source_parent_identity == records["t1_hidden"].source_identity
            assert records["t1_hidden"].source_parent_identity == records["t1_a"].source_identity
            assert records["t1_b"].source_root_identity == records["t3_old"].source_identity
            for path in ("old/", "old/comment/b/", "old/comment/hidden/"):
                assert fixture.visited.count("/r/fixture/comments/" + path + "?sort=new") == 1
            assert len(result.completion.exclusions) == (1 if mode == "removed-context" else 0)
            if mode == "removed-context":
                assert (
                    result.completion.exclusions[0].source_identity
                    == records["t1_b"].source_identity
                )
                assert result.completion.exclusions[0].reason == "removed"


@pytest.mark.browser
def test_coupled_reddit_collects_old_roots_once_and_reuses_committed_parents(
    tmp_path: Path,
) -> None:
    """Both passes, pagination and old-root context complete before one validated result exists."""
    Initializer().initialize()
    fixture = RedditRetrievalFixture()
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            collector = fixture.collector(browser)
            result = collector.collect()
            assert len(browser.owned_page().context.pages) == 1
            records = {record.payload["id"]: record for record in result.records}
            assert set(records) == {
                "t3_new",
                "t3_old",
                "t3_other",
                "t1_a",
                "t1_b",
                "t1_c",
                "t1_d",
                "t1_future",
            }
            assert records["t1_b"].source_parent_identity == records["t1_a"].source_identity
            assert records["t1_b"].source_root_identity == records["t3_old"].source_identity
            assert records["t1_b"].source_posted_at == datetime(
                2026, 11, 28, 11, 0, 0, 123000, tzinfo=UTC
            )
            posts, comments = result.completion.passes
            assert isinstance(posts, FeedCompletion) and isinstance(comments, FeedCompletion)
            assert len(posts.observations) == 1 and len(comments.observations) == 4
            assert comments.newest_timestamp == datetime(2026, 11, 28, 11, tzinfo=UTC)
            assert all(item.precision == "second" for item in comments.observations)
            assert set(collector.expanded) == {"t3_old", "t3_other"}
            assert fixture.visited.count("/r/fixture/comments/old/?sort=new") == 1
            assert fixture.visited.count("/r/fixture/comments/other/?sort=new") == 1
            assert fixture.visited.count("/r/fixture/comments/?count=25&after=t1_a") == 1
            assert fixture.visited.count("/r/fixture/comments/") == 1
            assert fixture.removed_pending
            fixture.records = {record.source_identity: record for record in result.records}
            fixture.visited.clear()
            repeated = fixture.collector(browser).collect()
            assert not any("sort=new" in url for url in fixture.visited)
            assert len(repeated.records) == 5
            assert repeated.completion.passes == result.completion.passes
            fixture.mode = "scroll"
            scrolled = fixture.collector(browser).collect()
            assert scrolled.completion.passes == result.completion.passes


@pytest.mark.browser
def test_coupled_reddit_empty_terminal_page_preserves_prior_comments(tmp_path: Path) -> None:
    """An explicit empty continuation completes the pass with earlier records and parent links."""
    Initializer().initialize()
    fixture = RedditRetrievalFixture()
    fixture.mode = "terminal-empty"
    fixture.now = datetime(2026, 11, 28, 11, 30, tzinfo=UTC)
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            result = fixture.collector(browser).collect()
            posts, comments = result.completion.passes
            assert isinstance(posts, FeedCompletion) and isinstance(comments, FeedCompletion)
            assert posts.reason == "cutoff_reached"
            assert comments.reason == "feed_exhausted"
            assert comments.boundary_timestamp is None
            assert len(comments.observations) == 2
            records = {record.payload["id"]: record for record in result.records}
            assert records["t1_b"].source_parent_identity == records["t1_a"].source_identity
            assert records["t1_a"].source_parent_identity == records["t3_old"].source_identity
            assert {records[key].source_identity for key in ("t1_a", "t1_b")} == {
                item.source_identity for item in comments.observations
            }
            assert fixture.visited.count("/r/fixture/comments/?count=25&after=t1_a") == 1


@pytest.mark.browser
def test_coupled_reddit_nonempty_terminal_page_collects_remaining_comments(tmp_path: Path) -> None:
    """A verified previous-only final page completes before the cutoff without losing its records."""
    Initializer().initialize()
    fixture = RedditRetrievalFixture()
    fixture.mode = "terminal"
    fixture.now = datetime(2026, 11, 28, 11, 30, tzinfo=UTC)
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            result = fixture.collector(browser).collect()
            posts, comments = result.completion.passes
            assert isinstance(posts, FeedCompletion) and isinstance(comments, FeedCompletion)
            assert posts.reason == "cutoff_reached"
            assert comments.reason == "feed_exhausted"
            assert comments.boundary_timestamp is None
            assert len(comments.observations) == 4
            assert min(item.created_at for item in comments.observations) > comments.cutoff
            records = {record.payload["id"]: record for record in result.records}
            assert records["t1_c"].source_parent_identity == records["t1_a"].source_identity
            assert records["t1_d"].source_parent_identity == records["t3_other"].source_identity
            assert {records[key].source_identity for key in ("t1_c", "t1_d")} <= {
                item.source_identity for item in comments.observations
            }
            assert fixture.visited.count("/r/fixture/comments/?count=25&after=t1_a") == 1
            assert not any("before=" in url for url in fixture.visited)
            warnings = [
                event for event in fixture.events if event.operation == "collection.feed.exhausted"
            ]
            assert len(warnings) == 1 and warnings[0].severity == "warning"
            assert warnings[0].details["cutoff"] == comments.cutoff.isoformat()
            assert warnings[0].details["oldest_available"] == "2026-11-25T12:00:00+00:00"


@pytest.mark.browser
def test_coupled_reddit_empty_success_and_second_pass_failures(tmp_path: Path) -> None:
    """Verified emptiness succeeds; loss after preflight or unexplained truncation cannot return a batch."""
    Initializer().initialize()
    fixture = RedditRetrievalFixture()
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            fixture.mode = "empty"
            result = fixture.collector(browser).collect()
            assert result.records == [] and len(result.completion.passes) == 2
            assert all(item.reason == "feed_exhausted" for item in result.completion.passes)
            for mode, message in (
                ("disappeared", "redirected outside"),
                ("return_lost", "redirected outside"),
                ("truncated", "true exhaustion"),
            ):
                fixture.mode, fixture.comments_visits = mode, 0
                fixture.events.clear()
                with pytest.raises(AudreError, match=message):
                    fixture.collector(browser).collect()
                assert len(browser.owned_page().context.pages) == 1
                staged = [
                    event.details["pass"]
                    for event in fixture.events
                    if event.operation == "collection.pass.completed"
                ]
                assert staged == ["metadata", "posts"]
            fixture.mode, fixture.comments_visits = "deleted", 0
            fixture.events.clear()
            deleted = fixture.collector(browser).collect()
            records = {record.payload["id"]: record for record in deleted.records}
            assert "t3_old" not in records
            assert records["t1_b"].parent_unavailable_reason == "deleted"
            assert len(deleted.completion.exclusions) == 1
            assert (
                deleted.completion.exclusions[0].source_identity
                == records["t1_b"].source_parent_identity
            )
            assert records["t1_a"].source_parent_identity == records["t1_b"].source_parent_identity
            assert records["t1_c"].source_parent_identity == records["t1_a"].source_identity
            assert (
                sum(
                    event.operation == "collection.individual.unavailable"
                    for event in fixture.events
                )
                == 1
            )
            fixture.mode, fixture.comments_visits = "deleted-ancestor", 0
            fixture.events.clear()
            unavailable = fixture.collector(browser).collect()
            records = {record.payload["id"]: record for record in unavailable.records}
            assert "t1_a" not in records and "t3_old" in records
            for identifier in ("t1_b", "t1_c"):
                assert records[identifier].parent_unavailable_reason == "deleted"
                assert records[identifier].parent_verified_at is not None
                assert records[identifier].source_root_identity == records["t3_old"].source_identity
            assert records["t1_b"].source_parent_identity == records["t1_c"].source_parent_identity
            assert records["t1_future"].parent_unavailable_reason is None
            assert len(unavailable.completion.exclusions) == 1
            assert (
                unavailable.completion.exclusions[0].source_identity
                == records["t1_b"].source_parent_identity
            )
            exclusions = [
                event
                for event in fixture.events
                if event.operation == "collection.individual.unavailable"
            ]
            assert len(exclusions) == 1
            assert exclusions[0].details["source_id"] == "t1_a"
            assert exclusions[0].details["reason"] == "deleted"
