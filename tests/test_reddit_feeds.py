"""Verify required Reddit feed modes, source precision and saved listing cursors headlessly."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Route

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.domain.errors import AudreError, AuthenticationRequired
from audre.sites.reddit import Reddit
from audre.sites.reddit_data import RedditTarget
from audre.sites.reddit_feeds import RedditFeeds
from audre.sites.reddit_discussion import RedditDiscussion
from audre.sites.reddit_page import RedditPage
from audre.sites.traversal import TargetDeadline


class RedditFeedFixture:
    """Serve the two distinct source layouts established by authenticated investigation."""

    def __init__(self) -> None:
        self.ranked: bool = False
        self.redirect_comments: bool = False
        self.empty: bool = False
        self.pagination: str = ""

    def route(self, route: Route) -> None:
        """Keep source continuations as ordinary scoped browser navigation."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.reddit.com":
            route.abort()
            return
        if location.path.endswith("/comments/"):
            if self.redirect_comments:
                route.fulfill(status=302, headers={"Location": "/r/fixture/new/"})
                return
            identifier = "second" if location.query else "first"
            body = '<body class="listing-page loggedin"><form method="post" action="/logout" hidden></form><div id="siteTable">'
            if self.empty:
                body += '<p class="noresults">There does not seem to be anything here</p>'
            else:
                body += (
                    f'<div class="thing comment" data-fullname="t1_{identifier}" data-subreddit="Fixture" '
                    + f'data-permalink="/r/fixture/comments/root/title/{identifier}/">'
                    + '<div class="entry"><p class="tagline"><a class="author">Source author</a>'
                    + '<time datetime="2026-11-28T11:00:00+00:00">Source time</time></p>'
                    + '<div class="md">Observed source comment</div></div></div>'
                )
            body += self.pagination + "</div>"
            if not location.query and not self.empty:
                body += '<span class="next-button"><a href="https://www.reddit.com/r/fixture/comments/?count=25&amp;after=t1_first">next</a></span>'
            body += "</body>"
        else:
            mode = "hot" if self.ranked else "new"
            body = '<body><shreddit-app user-logged-in="true">Account</shreddit-app>'
            body += f'<shreddit-feed reload-url="/svc/shreddit/community-more-posts/{mode}/?name=Fixture">'
            if self.empty:
                body += '<p class="noresults">There does not seem to be anything here</p>'
            else:
                body += (
                    '<shreddit-post id="t3_root" subreddit-prefixed-name="r/Fixture" '
                    + 'permalink="/r/fixture/comments/root/title/" post-title="Title" '
                    + 'created-timestamp="2026-11-28T10:00:00.123000Z" stickied="false">'
                    + '<div slot="text-body">Source post</div></shreddit-post>'
                    + '<faceplate-partial src="/svc/shreddit/community-more-posts/new/?name=Fixture&amp;after=source-cursor" loading="programmatic"></faceplate-partial>'
                )
            body += "</shreddit-feed></body>"
        route.fulfill(content_type="text/html", body="<html>" + body + "</html>")


@pytest.mark.browser
def test_reddit_layouts_preserve_rendered_paragraphs_and_code_consistently(tmp_path: Path) -> None:
    """HTML indentation cannot change content while paragraph and preformatted text survive."""
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit-text", PacingPolicy("fast")) as browser:
            body = "<p>First paragraph</p><p>Second <strong>paragraph</strong><br>Next line</p><pre>  code\n    indentation</pre>"
            indented = body.replace("</p><p>", "</p>\n          <p>")
            browser.owned_page().set_content(
                '<shreddit-comment><div slot="comment">'
                + indented
                + '</div></shreddit-comment><div id="siteTable"><div class="thing comment">'
                + '<div class="entry"><div class="md">'
                + body
                + "</div></div></div></div>"
            )
            modern = browser.evaluate(f"({RedditPage.snapshot})().comments[0].body")
            legacy = browser.evaluate(f"({RedditFeeds.comments_snapshot})().comments[0].body")
            assert modern == legacy
            assert (
                modern
                == "First paragraph\n\nSecond paragraph\nNext line\n\n  code\n    indentation"
            )


@pytest.mark.browser
def test_reddit_comments_empty_id_marker_requires_listing_scope(tmp_path: Path) -> None:
    """Recognize the source's empty marker without accepting an unrelated page error."""
    fixture = RedditFeedFixture()
    fixture.empty = True
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            feeds = RedditFeeds(browser, Reddit(), target, TargetDeadline(30))
            assert feeds.open_comments().exhausted
            browser.evaluate("""() => {
                    const marker = document.querySelector('#siteTable .noresults');
                    marker.id = 'noresults';
                    marker.className = 'error';
                }""")
            page = feeds.comments()
            assert page.listing and page.empty and page.exhausted
            assert page.comments == [] and page.next_urls == []
            browser.evaluate(
                "() => document.body.appendChild(document.querySelector('#noresults'))"
            )
            with pytest.raises(AudreError, match="not positively available"):
                feeds.comments()


@pytest.mark.browser
def test_reddit_comments_terminal_pagination_requires_scoped_source_evidence(
    tmp_path: Path,
) -> None:
    """Missing, malformed, unrelated or forward navigation cannot masquerade as a final page."""
    fixture = RedditFeedFixture()
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    previous = (
        '<div class="nav-buttons"><span class="nextprev">view more: '
        + '<span class="prev-button"><a href="/r/fixture/comments/?count=26&amp;before=t1_second" '
        + 'rel="nofollow prev">‹ prev</a></span></span></div>'
    )
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            feeds = RedditFeeds(browser, Reddit(), target, TargetDeadline(180))
            first = feeds.open_comments()
            assert not first.exhausted
            cursor = first.next_urls[0]
            for pagination, exhausted in (
                (previous, True),
                ("", False),
                (previous.replace('class="nav-buttons"', 'class="unrelated"'), False),
                (previous.replace('rel="nofollow prev"', 'rel="nofollow"'), False),
                (previous.replace('href="', 'data-href="'), False),
                (previous + '<span class="next-button"></span>', False),
                (previous + '<a rel="next">next</a>', False),
                (
                    previous
                    + '<span class="next-button"><a href="?after=t1_second">next</a></span>',
                    False,
                ),
            ):
                fixture.pagination = pagination
                page = feeds.open_comments(cursor)
                assert page.exhausted is exhausted, pagination
                assert page.comments[0].id == "t1_second"
                assert not page.empty
            for pagination in (
                previous.replace("/r/fixture/", "/r/other/"),
                previous.replace("/r/fixture/", "https://example.com/r/fixture/"),
                previous.replace("before=t1_second", "before=t1_wrong"),
                previous.replace("before=t1_second", "before=t3_second"),
                previous.replace("before=t1_second", "after=t1_second"),
                previous.replace("before=t1_second", "before=t1_second&amp;before=t1_other"),
                previous.replace("count=26", "count=invalid"),
                previous + previous.replace("count=26", "count=27"),
            ):
                fixture.pagination = pagination
                with pytest.raises(AudreError):
                    feeds.open_comments(cursor)
            fixture.pagination = ""
            fixture.empty = True
            assert feeds.open_comments().exhausted


@pytest.mark.browser
def test_required_reddit_feeds_verify_source_modes_and_restore_exact_cursor(tmp_path: Path) -> None:
    """A correct URL alone is insufficient, and saved comment positions survive other navigation."""
    fixture = RedditFeedFixture()
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            feeds = RedditFeeds(browser, Reddit(), target, TargetDeadline(180))
            posts = feeds.open_posts()
            assert posts.source.posts[0].id == "t3_root"
            assert posts.placements["t3_root"] == "chronological"
            assert posts.cursor == "source-cursor"
            first = feeds.open_comments()
            assert first.comments[0].id == "t1_first"
            assert first.comments[0].posted == "2026-11-28T11:00:00+00:00"
            saved = first.next_urls[0]
            second = feeds.open_comments(saved)
            assert second.comments[0].id == "t1_second"
            feeds.open_posts()
            assert feeds.open_comments(saved).comments[0].id == "t1_second"
            fixture.ranked = True
            with pytest.raises(AudreError, match="New ordering"):
                feeds.open_posts()
            fixture.ranked = False
            fixture.empty = True
            assert feeds.open_posts().empty and feeds.open_comments().empty
            fixture.redirect_comments = True
            with pytest.raises(AudreError, match="redirected outside"):
                feeds.open_comments()
            for url in (
                "https://www.reddit.com/r/other/comments/?after=t1_first",
                "https://www.reddit.com/r/fixture/comments/root/title/",
                "https://www.reddit.com/r/fixture/comments/?after=t3_post",
            ):
                with pytest.raises(AudreError):
                    feeds.comments_url(url)
            for path in ("/login/", "/challenge/"):
                browser.navigate("https://www.reddit.com" + path)
                with pytest.raises(AuthenticationRequired):
                    feeds.ready("comments")
                with pytest.raises(AuthenticationRequired):
                    RedditDiscussion(
                        browser, Reddit(), target, "t3_root", TargetDeadline(30)
                    ).ready()
