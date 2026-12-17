"""Verify complete Reddit discussion traversal with real headless source fixtures."""

from __future__ import annotations

import html
import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Error as BrowserError, Route, TimeoutError as BrowserTimeout

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.domain.errors import AudreError, AuthenticationRequired, ConfigurationError
from audre.sites.discussion import DiscussionTraversal, IndividualUnavailable
from audre.sites.discussion_dom import DiscussionDOM
from audre.sites.reddit import Reddit
from audre.sites.reddit_data import RedditData, RedditTarget
from audre.sites.reddit_discussion import RedditDiscussion
from audre.sites.reddit_page import RedditPage
from audre.sites.traversal import TargetDeadline


class CompleteRedditFixture:
    """Serve explicit source ancestry, asynchronous loading and scoped continuation pages."""

    def __init__(self) -> None:
        self.mode: str = "success"
        self.visited: list[str] = []

    @staticmethod
    def comment(identifier: str, parent: str | None, depth: int, children: str = "") -> str:
        """Retain source parent attributes independently of visual nesting."""
        parent_attribute = f' parentid="{parent}"' if parent else ""
        return (
            f'<shreddit-comment thingid="t1_{identifier}" postid="t3_abc" depth="{depth}"{parent_attribute} '
            + f'permalink="/r/fixture/comments/abc/title/{identifier}/" created="2026-11-27T12:00:00Z">'
            + f'<div slot="comment">Comment {identifier}</div>{children}</shreddit-comment>'
        )

    def route(self, route: Route) -> None:
        """Keep all browser requests in an isolated fixture and expose ordinary source links."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.reddit.com":
            route.abort()
            return
        self.visited.append(location.path)
        if self.mode == "deleted":
            route.fulfill(
                content_type="text/html",
                body='<shreddit-app user-logged-in="true">Account</shreddit-app><main>This post was deleted by the person who originally posted it</main>',
            )
            return
        continuation = "/comment/" in location.path
        mode = "best" if self.mode == "ranked" else "new"
        post = (
            '<shreddit-app user-logged-in="true">Account</shreddit-app>'
            + '<shreddit-post id="t3_abc" subreddit-prefixed-name="r/fixture" '
            + 'permalink="/r/fixture/comments/abc/title/" post-title="Title" '
            + 'created-timestamp="2026-11-26T12:00:00Z">'
            + f'<div slot="text-body" id="post-body">{"Complete post text" if continuation else "Short"}</div>'
        )
        if not continuation:
            post += "<button onclick=\"document.getElementById('post-body').textContent='Complete post text';this.remove()\">Read more</button>"
        post += (
            '</shreddit-post><shreddit-comments-sort-dropdown path="/svc/comments?sort='
            + mode
            + '"></shreddit-comments-sort-dropdown>'
        )
        if continuation:
            content = self.comment("c80", "t1_c79", 80)
        else:
            content = ""
            for index in reversed(range(80)):
                content = self.comment(
                    f"c{index}", f"t1_c{index - 1}" if index else None, index, content
                )
            content += (
                '<shreddit-comment thingid="t1_collapsed" postid="t3_abc" depth="0" collapsed '
                + 'permalink="/r/fixture/comments/abc/title/collapsed/">'
                + '<details role="article"><summary>Collapsed author</summary>'
                + '<div slot="comment">Accessible collapsed comment</div></details></shreddit-comment>'
            )
            extra = json.dumps(self.comment("later", None, 0))
            effect = (
                f"this.insertAdjacentHTML('beforebegin',{extra});this.remove();"
                if self.mode != "stalled"
                else ""
            )
            handler = (
                "const tree=document.querySelector('shreddit-comment-tree');tree.setAttribute('aria-busy','true');setTimeout(()=>{"
                + effect
                + "tree.removeAttribute('aria-busy');},200)"
            )
            content += (
                f'<button onclick="{html.escape(handler, quote=True)}">View more comments</button>'
            )
            content += '<a slot="more-comments-permalink" href="/r/fixture/comments/abc/title/c79/?force-legacy-sct=1">More replies</a>'
            content += '<a slot="more-comments-permalink" hidden href="/r/fixture/comments/abc/title/hidden/">More replies</a>'
        route.fulfill(
            content_type="text/html",
            body=(
                "<html><head><style>shreddit-post,shreddit-comment-tree,shreddit-comment {display:block}</style></head><body>"
                + post
                + '<shreddit-comment-tree post-id="t3_abc">'
                + content
                + "</shreddit-comment-tree></body></html>"
            ),
        )


class FocusedRedditFixture:
    """Expose a source-linked legacy subtree with explicit parents and relative visual depth."""

    def __init__(self, mode: str) -> None:
        self.mode: str = mode

    def route(self, route: Route) -> None:
        """Serve only controlled source pages, including invalid continuation evidence."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.reddit.com":
            route.abort()
            return
        focused = "/comment/" in location.path
        post = (
            '<shreddit-app user-logged-in="true">Account</shreddit-app>'
            + '<shreddit-post id="t3_abc" subreddit-prefixed-name="r/fixture" '
            + 'permalink="/r/fixture/comments/abc/title/" post-title="Root">Root</shreddit-post>'
        )
        comment = CompleteRedditFixture.comment
        if not focused:
            content = (
                '<shreddit-comments-sort-dropdown path="/svc/comments?sort=new"></shreddit-comments-sort-dropdown>'
                + '<shreddit-comment-tree post-id="t3_abc">'
                + comment("a", None, 0)
                + comment("b", "t1_a", 1)
                + '<a slot="more-comments-permalink" href="/r/fixture/comments/abc/comment/b/?force-legacy-sct=1">More replies</a>'
                + "</shreddit-comment-tree>"
            )
        else:
            root = "other" if self.mode == "wrong-root" else "abc"
            focus = "other" if self.mode == "wrong-focus" else "b"
            sort = (
                '<shreddit-comments-sort-dropdown path="/svc/comments?sort=best"></shreddit-comments-sort-dropdown>'
                if self.mode == "ranked"
                else ""
            )
            content = (
                sort
                + f'<shreddit-comment-tree thingid="t1_{focus}" permalink="/r/fixture/comments/{root}/title/">'
                + (
                    ""
                    if self.mode == "missing-focus"
                    else comment("b", None if self.mode == "missing-parent" else "t1_a", 0)
                )
                + comment("c", "t1_b", 1)
                + '<shreddit-comment thingid="t1_gone" parentid="t1_b" depth="1" is-comment-deleted>'
                + comment("d", "t1_gone", 2)
                + "</shreddit-comment></shreddit-comment-tree>"
            )
        route.fulfill(
            content_type="text/html",
            body=(
                "<style>shreddit-post,shreddit-comment-tree,shreddit-comment{display:block}</style>"
                + post
                + content
            ),
        )


@pytest.mark.browser
@pytest.mark.parametrize("authorized,authenticated", [(False, True), (True, True), (True, False)])
def test_reddit_mature_confirmation_requires_authorization_and_reads_discussion(
    tmp_path: Path, authorized: bool, authenticated: bool
) -> None:
    """Confirm the observed gate only when enabled, then verify real discussion extraction."""
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    source = (
        '<shreddit-app user-logged-in="true">Account</shreddit-app>'
        + "<style>shreddit-post,shreddit-comment-tree{display:block}</style>"
        + '<shreddit-post id="t3_abc" subreddit-prefixed-name="r/fixture" '
        + 'permalink="/r/fixture/comments/abc/title/" post-title="Confirmed discussion">'
        + '<div slot="text-body">Accessible source text</div></shreddit-post>'
        + '<shreddit-comment-tree post-id="t3_abc" total-comments="0"></shreddit-comment-tree>'
    )
    handler = (
        "document.body.dataset.confirmations=String(Number(document.body.dataset.confirmations)+1);"
        + "setTimeout(()=>{document.body.innerHTML="
        + json.dumps(source)
        + "},100)"
    )
    gate = (
        '<body data-confirmations="0">'
        + (
            '<shreddit-app user-logged-in="true">Account</shreddit-app>'
            if authenticated
            else '<input name="password" type="password">'
        )
        + "<h1>Mature Content</h1><p>To continue, confirm you are over 18.</p>"
        + f'<button onclick="{html.escape(handler, quote=True)}">'
        + "<span><span>Yes, I'm over 18</span></span></button>"
        + "</body>"
    )
    site = Reddit()
    site.confirm_mature_content = authorized
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "mature", PacingPolicy("fast")) as browser:
            browser.owned_page().route(
                "**/*", lambda route: route.fulfill(content_type="text/html", body=gate)
            )
            deadline = TargetDeadline(5)
            adapter = RedditDiscussion(browser, site, target, "t3_abc", deadline)
            traversal = DiscussionTraversal(adapter, deadline, lambda: None)
            url = target.url + "comments/abc/"
            if not authenticated:
                with pytest.raises(AuthenticationRequired):
                    traversal.collect(url)
                assert browser.evaluate("Number(document.body.dataset.confirmations)") == 0
                return
            if not authorized:
                with pytest.raises(ConfigurationError, match="confirm_mature_content"):
                    traversal.collect(url)
                assert browser.evaluate("Number(document.body.dataset.confirmations)") == 0
                return
            result = traversal.collect(url)
            assert browser.evaluate("Number(document.body.dataset.confirmations)") == 1
            assert len(result.items) == 1
            assert result.items[0].id == "t3_abc"
            assert result.items[0].payload["content"] == (
                "Confirmed discussion\n\nAccessible source text"
            )


@pytest.mark.browser
def test_reddit_empty_discussion_requires_explicit_zero_and_no_remaining_work(
    tmp_path: Path,
) -> None:
    """Accept a verified empty tree without a sort menu, preserving contradictory evidence."""
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    source = (
        "<style>shreddit-post,shreddit-comment-tree,shreddit-comment{display:block}</style>"
        + '<shreddit-app user-logged-in="true">Account</shreddit-app>'
        + '<shreddit-post id="t3_abc" subreddit-prefixed-name="r/fixture" '
        + 'permalink="/r/fixture/comments/abc/title/" post-title="Empty discussion"></shreddit-post>'
    )
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit-empty", PacingPolicy("fast")) as browser:
            page = browser.owned_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=source))
            browser.navigate(target.url + "comments/abc/?sort=new")
            cases = [
                ('total-comments="0"', "", "", True),
                ("", "", "", False),
                ('total-comments="1"', "", "", False),
                ('total-comments="0"', CompleteRedditFixture.comment("one", None, 0), "", False),
                ('total-comments="0"', "<button>View more comments</button>", "", False),
                (
                    'total-comments="0"',
                    '<a slot="more-comments-permalink" href="/r/fixture/comments/abc/comment/one/">More replies</a>',
                    "",
                    False,
                ),
                (
                    'total-comments="0"',
                    "",
                    '<shreddit-comments-sort-dropdown path="/svc/comments?sort=best"></shreddit-comments-sort-dropdown>',
                    False,
                ),
            ]
            for attributes, children, sort, expected in cases:
                page.set_content(
                    source
                    + sort
                    + f'<shreddit-comment-tree post-id="t3_abc" {attributes}>'
                    + children
                    + "</shreddit-comment-tree>"
                )
                adapter = RedditDiscussion(browser, Reddit(), target, "t3_abc", TargetDeadline(30))
                traversal = DiscussionTraversal(adapter, adapter.deadline, lambda: None)
                if expected:
                    snapshot = traversal.snapshot()
                    assert snapshot.inclusive and snapshot.settled
                    assert [item.id for item in adapter.items()] == ["t3_abc"]
                else:
                    with pytest.raises(AudreError, match="inclusive comment mode"):
                        traversal.snapshot()


@pytest.mark.browser
@pytest.mark.parametrize(
    "mode",
    [
        "success",
        "wrong-root",
        "wrong-focus",
        "missing-focus",
        "missing-parent",
        "ranked",
        "unlinked",
    ],
)
def test_reddit_focused_continuations_require_verified_source_links_and_parent_ids(
    tmp_path: Path, mode: str
) -> None:
    """Accept real focused continuations without mistaking relative depth for a root relationship."""
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / mode, PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", FocusedRedditFixture(mode).route)
            deadline = TargetDeadline(60)
            adapter = RedditDiscussion(browser, Reddit(), target, "t3_abc", deadline)
            url = target.url + "comments/abc/"
            if mode == "unlinked":
                url += "comment/b/?force-legacy-sct=1"
            traversal = DiscussionTraversal(adapter, deadline, lambda: None)
            if mode != "success":
                with pytest.raises(AudreError, match="identity"):
                    traversal.collect(url)
                return
            result = traversal.collect(url)
            items = {item.id: item for item in result.items}
            assert result.pages == 2 and len(items) == 5
            assert items["t1_b"].kind == "reply" and items["t1_b"].parent is not None
            assert items["t1_b"].parent.id == "t1_a"
            assert items["t1_c"].parent is not None and items["t1_c"].parent.id == "t1_b"
            assert items["t1_d"].parent is not None and items["t1_d"].parent.id == "t1_gone"
            assert items["t1_d"].parent_unavailable_reason == "deleted"


@pytest.mark.browser
def test_reddit_feed_linked_focused_context_without_legacy_query(tmp_path: Path) -> None:
    """Verify a feed permalink's focused tree against the established root and explicit parents."""
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "feed-context", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", FocusedRedditFixture("success").route)
            adapter = RedditDiscussion(browser, Reddit(), target, "t3_abc", TargetDeadline(60))
            adapter.open(target.url + "comments/abc/")
            adapter.read()
            url = target.url + "comments/abc/comment/b/"
            adapter.context_urls.add(adapter.canonical_url(url))
            result = DiscussionTraversal(adapter, adapter.deadline, lambda: None).collect(url)
            items = {item.id: item for item in result.items}
            assert items["t1_b"].parent is not None
            assert items["t1_b"].parent.id == "t1_a"
            assert items["t1_c"].parent is not None
            assert items["t1_c"].parent.id == "t1_b"
            assert items["t1_d"].parent_unavailable_reason == "deleted"


@pytest.mark.browser
def test_complete_reddit_discussion_expands_text_replies_and_continuations(tmp_path: Path) -> None:
    """Read all accessible fixture content, including an 80-deep reply and a second page."""
    fixture = CompleteRedditFixture()
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(120)
            adapter = RedditDiscussion(browser, Reddit(), target, "t3_abc", deadline)
            result = DiscussionTraversal(adapter, deadline, lambda: None).collect(
                target.url + "comments/abc/"
            )
            assert result.pages == 2 and result.expansions == 3
            assert len(result.items) == 84
            items = {item.id: item for item in result.items}
            assert items["t3_abc"].payload["content"] == "Title\n\nComplete post text"
            assert items["t1_c80"].parent is not None and items["t1_c80"].parent.id == "t1_c79"
            assert items["t1_c80"].root is not None and items["t1_c80"].root.id == "t3_abc"
            assert items["t1_collapsed"].payload["content"] == "Accessible collapsed comment"
            assert fixture.visited == [
                "/r/fixture/comments/abc/",
                "/r/fixture/comments/abc/comment/c79/",
            ]
            browser.owned_page().set_content("<shreddit-comment></shreddit-comment>" * 20_001)
            with pytest.raises(BrowserError, match="parsing budget"):
                browser.evaluate(RedditPage.snapshot)
            browser.owned_page().set_content('<main aria-busy="true">Loading comments</main>')
            with pytest.raises(BrowserTimeout):
                DiscussionDOM(
                    browser, "[document.querySelector('main')]", TargetDeadline(0.4)
                ).read()
            browser.owned_page().set_content("<main>Ready comments</main>")
            settled = DiscussionDOM(
                browser, "[document.querySelector('main')]", TargetDeadline(5)
            ).read()
            assert not settled.busy and settled.controls == []
            browser.owned_page().set_content(
                '<shreddit-post id="t3_abc" subreddit-prefixed-name="r/fixture" '
                + 'permalink="/r/fixture/comments/abc/title/" post-title="Source post"></shreddit-post>'
                + '<shreddit-comment-tree post-id="t3_abc"><shreddit-comment thingid="t1_deleted" '
                + 'depth="0" is-comment-deleted>'
                + fixture.comment("child", "t1_deleted", 1)
                + "</shreddit-comment></shreddit-comment-tree>"
            )
            data = RedditData(target)
            data.consume(browser.evaluate(RedditPage.snapshot))
            items = data.thread("t3_abc")
            assert [item.id for item in items] == ["t3_abc", "t1_child"]
            assert items[1].parent_unavailable_reason == "deleted"
            assert items[1].parent is not None and items[1].parent.id == "t1_deleted"


@pytest.mark.browser
@pytest.mark.parametrize(
    "notice",
    [
        "Comment removed by moderator",
        "Comment removed by Reddit",
        'This comment was removed because it violated <a href="https://support.reddithelp.com/hc/articles/360043512931-Don-t-break-the-site">Reddit Rule 8</a> on automated accounts.',
    ],
)
def test_reddit_removed_parent_requires_its_own_visible_source_notice(
    tmp_path: Path, notice: str
) -> None:
    """Retain replies to a removed comment without interpreting author deletion or quoted text."""
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit-removed", PacingPolicy("fast")) as browser:
            browser.owned_page().set_content(
                "<style>shreddit-comment{display:block}</style>"
                + '<shreddit-post id="t3_abc" subreddit-prefixed-name="r/fixture" '
                + 'permalink="/r/fixture/comments/abc/title/" post-title="Source post"></shreddit-post>'
                + '<shreddit-comment-tree post-id="t3_abc">'
                + '<shreddit-comment thingid="t1_removed" depth="0" is-author-deleted '
                + 'permalink="/r/fixture/comments/abc/comment/removed/">'
                + '<div slot="commentMeta"><span>[deleted]</span></div>'
                + f'<div><p id="notice">\n  {notice}\n    </p></div>'
                + CompleteRedditFixture.comment("child", "t1_removed", 1)
                + '</shreddit-comment><shreddit-comment thingid="t1_quoted" depth="0" '
                + 'is-author-deleted permalink="/r/fixture/comments/abc/comment/quoted/">'
                + f'<div slot="comment"><p>{notice}</p></div>'
                + "</shreddit-comment></shreddit-comment-tree>"
            )
            data = RedditData(target)
            data.consume(browser.evaluate(RedditPage.snapshot))
            items = {item.id: item for item in data.thread("t3_abc")}
            assert set(items) == {"t3_abc", "t1_child", "t1_quoted"}
            assert items["t1_child"].parent_unavailable_reason == "removed"
            assert items["t1_child"].parent_verified_at is not None
            assert items["t1_child"].parent is not None
            assert items["t1_child"].parent.id == "t1_removed"
            assert data.comments["t1_quoted"].unavailable is None
            browser.owned_page().evaluate("document.getElementById('notice').hidden=true")
            data = RedditData(target)
            data.consume(browser.evaluate(RedditPage.snapshot))
            with pytest.raises(AudreError, match="unresolved ancestry or unreadable"):
                data.thread("t3_abc")


@pytest.mark.browser
@pytest.mark.parametrize(
    "mode,message",
    [
        ("ranked", "inclusive comment mode"),
        ("stalled", "three completed loads"),
        ("deleted", "individual discussion unavailable"),
    ],
)
def test_reddit_discussion_refuses_ranked_or_stalled_completion(
    tmp_path: Path, mode: str, message: str
) -> None:
    """A valid URL cannot replace source-mode evidence or exhaust a still-visible control."""
    fixture = CompleteRedditFixture()
    fixture.mode = mode
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "reddit", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(120)
            adapter = RedditDiscussion(browser, Reddit(), target, "t3_abc", deadline)
            with pytest.raises(AudreError, match=message) as error:
                DiscussionTraversal(adapter, deadline, lambda: None).collect(
                    target.url + "comments/abc/"
                )
            if mode == "deleted":
                assert isinstance(error.value, IndividualUnavailable)
                assert error.value.reason == "deleted" and error.value.post_id == "t3_abc"
