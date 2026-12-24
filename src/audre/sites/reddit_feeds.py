"""Verify Reddit's modern New feed and legacy community-wide comments listing."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Literal
from urllib.parse import parse_qs, urlencode, urlsplit

from pydantic import Field, ValidationError

from audre.domain.contracts import Contract
from audre.domain.errors import AudreError, AuthenticationRequired
from audre.domain.interfaces import CollectionBrowserOperations
from audre.sites.collection import SourceItem, SourceReference
from audre.sites.discussion import DiscussionControl
from audre.sites.discussion_dom import DiscussionDOM
from audre.sites.login import FormLoginSite
from audre.sites.reddit_data import RedditData, RedditSnapshot, RedditTarget
from audre.sites.reddit_page import RedditPage
from audre.sites.traversal import TargetDeadline


class RedditFeedComment(Contract):
    """Keep exact listing evidence without guessing the comment's unavailable parent depth."""

    id: str
    subreddit: str
    url: str
    body: str | None
    posted: str | None
    author: str | None
    parent: str | None = None

    def source_item(
        self, target: RedditTarget, parent: SourceReference, observed: datetime
    ) -> SourceItem:
        """Combine feed content with independently verified immediate parent context."""
        post_id = target.post_id(self.url)
        if post_id is None or self.body is None:
            raise AudreError("Reddit feed comment lacks scoped readable source content")
        if self.parent is not None and self.parent != parent.id:
            raise AudreError("Reddit comment feed parent contradicts retrieved context")
        kind = "comment" if parent.node_type == "post" else "reply"
        return SourceItem(
            kind=kind,
            id=self.id,
            parent=parent,
            root=SourceReference(kind="post", id=post_id),
            payload=RedditData.payload(self.id, kind, self.body, self.author),
            url=target.record_url(self.url, post_id, self.id),
            posted_at=RedditData.timestamp(self.posted),
            posted_precision="second",
            observed_at=observed,
        )


class RedditPostsPage(Contract):
    """Capture one ordered loaded batch and the returned source mode/continuation metadata."""

    source: RedditSnapshot
    reload: str | None
    continuation: str | None
    placements: dict[str, Literal["chronological", "pinned", "non_feed"]]
    empty: bool
    controls: list[DiscussionControl] = Field(default_factory=list)

    @property
    def cursor(self) -> str | None:
        """Identify source pagination without exposing unrelated navigation/session parameters."""
        return parse_qs(urlsplit(self.continuation or "").query).get("after", [None])[0]


class RedditCommentsPage(Contract):
    """Represent the community listing and positive evidence of its available endpoint."""

    listing: bool
    comments: list[RedditFeedComment] = Field(max_length=2000)
    next_urls: list[str] = Field(max_length=1)
    previous_urls: list[str] = Field(max_length=1)
    next_present: bool
    empty: bool

    @property
    def exhausted(self) -> bool:
        """Accept an empty listing or a populated, verified previous-only terminal page."""
        return self.empty or bool(
            self.comments and self.previous_urls and not self.next_urls and not self.next_present
        )


class RedditFeeds:
    """Navigate only normal source views, checking authentication, target and feed semantics."""

    comments_snapshot: str = """() => {
        const table = document.querySelector('#siteTable');
        const comments = [...(table?.querySelectorAll('.thing.comment') || [])];
        if (comments.length > 2000) throw new Error('Reddit comments listing exceeds parsing budget');
        const result = {
            listing: !!table && document.body.classList.contains('listing-page'),
            comments: comments.map(e=>({
                id:e.getAttribute('data-fullname'), subreddit:e.getAttribute('data-subreddit'),
                url:e.getAttribute('data-permalink'), body:e.querySelector('.entry .md')?.innerText.trim() ?? null,
                posted:e.querySelector('time[datetime]')?.getAttribute('datetime') ?? null,
                author:e.querySelector('.tagline .author')?.textContent.trim() ?? null,
                parent:e.getAttribute('data-parent-fullname')
            })),
            next_urls:[...new Set([...document.querySelectorAll('.next-button a[href]')].map(e=>e.href))],
            previous_urls:[...new Set([...(table?.querySelectorAll('.nav-buttons .prev-button a[rel~="prev"][href]') || [])].map(e=>e.href))],
            next_present:!!document.querySelector('.next-button, a[rel~="next"]'),
            empty:!!table?.querySelector('#noresults, .noresults') && comments.length === 0
        };
        if (JSON.stringify(result).length > 16777216) throw new Error('Reddit comments listing exceeds parsing budget');
        return result;
    }"""

    def __init__(
        self,
        browser: CollectionBrowserOperations,
        site: FormLoginSite,
        target: RedditTarget,
        deadline: TargetDeadline,
    ) -> None:
        self.browser: CollectionBrowserOperations = browser
        self.site: FormLoginSite = site
        self.target: RedditTarget = target
        self.deadline: TargetDeadline = deadline
        self.view: tuple[Literal["posts", "comments"], str] | None = None
        self.generation: int = browser.page_generation

    def comments_url(
        self, url: str | None = None, *, direction: Literal["after", "before"] = "after"
    ) -> str:
        """Validate a saved listing cursor without permitting a thread, another community or origin."""
        base = self.target.url + "comments/"
        if url is None:
            return base
        location = urlsplit(url)
        if not self.target.valid_origin(url) or location.path.lower().rstrip("/") != urlsplit(
            base
        ).path.rstrip("/"):
            raise AudreError("Reddit comments continuation left the required community feed")
        query = parse_qs(location.query)
        allowed: dict[str, str] = {}
        for key, values in query.items():
            if key not in {direction, "count"} or len(values) != 1:
                raise AudreError("Reddit comments cursor parameters were not recognized")
            value = values[0]
            if (key == direction and re.fullmatch(r"t1_[a-z0-9]+", value) is None) or (
                key == "count" and not value.isdecimal()
            ):
                raise AudreError("Reddit comments cursor is invalid")
            allowed[key] = value
        return base + ("?" + urlencode(allowed) if allowed else "")

    def ready(self, feed: Literal["posts", "comments"]) -> None:
        """Fail mode/target loss independently from recoverable authentication handoff."""
        self.deadline.check()
        generation = self.browser.page_generation
        if generation != self.generation and self.view is not None and self.view[0] == feed:
            self.generation = generation
            self.browser.navigate(self.view[1])
        expected = self.target.url + ("new/" if feed == "posts" else "comments/")
        location = urlsplit(self.browser.url)
        if self.target.valid_origin(self.browser.url) and (
            location.path.rstrip("/") == urlsplit(self.site.login_url).path.rstrip("/")
            or any(path in location.path for path in self.site.challenge_paths)
        ):
            raise AuthenticationRequired("Reddit session requires login", site=self.site.name)
        if not self.target.valid_origin(self.browser.url) or location.path.lower().rstrip(
            "/"
        ) != urlsplit(expected).path.rstrip("/"):
            raise AudreError(f"Required Reddit {feed} feed redirected outside its community view")
        self.site.require_authenticated(self.browser, timeout_ms=self.deadline.timeout_ms())
        if self.browser.evaluate(RedditPage.unavailable):
            raise AudreError(f"Required Reddit {feed} feed is unavailable")

    def open_posts(self) -> RedditPostsPage:
        """Open New Posts and verify returned source metadata before any collection work."""
        self.view = "posts", self.target.url + "new/"
        self.generation = self.browser.page_generation
        self.browser.navigate(self.view[1])
        self.ready("posts")
        self.browser.wait_visible("shreddit-feed", timeout_ms=self.deadline.timeout_ms())
        return self.posts()

    def posts(self) -> RedditPostsPage:
        """Read the loaded batch in DOM order, distinguishing pinned and non-feed placements."""
        self.ready("posts")
        dom = DiscussionDOM(
            self.browser,
            "[...document.querySelectorAll('shreddit-feed')]",
            self.deadline,
            pattern=r"^(Read more|See more|Show more)$",
        )
        state = dom.read()
        expression = """() => {
            const source = (SOURCE)();
            const feed = document.querySelector('shreddit-feed');
            const continuation = [...(feed?.querySelectorAll('faceplate-partial[src]') || [])]
                .find(e=>e.getAttribute('src').includes('/community-more-posts/new/'));
            const placements = {};
            for (const e of document.querySelectorAll('shreddit-post')) {
                const pinned = (e.hasAttribute('stickied') && e.getAttribute('stickied') !== 'false') ||
                    (e.hasAttribute('is-stickied') && e.getAttribute('is-stickied') !== 'false') ||
                    !!e.closest('community-highlight-carousel');
                placements[e.id] = pinned ? 'pinned' : e.closest('shreddit-feed') ? 'chronological' : 'non_feed';
            }
            return {source, reload:feed?.getAttribute('reload-url') ?? null,
                continuation:continuation?.getAttribute('src') ?? null, placements,
                empty:!!feed?.querySelector('.noresults') && source.posts.length === 0};
        }""".replace("SOURCE", RedditPage.snapshot)
        try:
            page = RedditPostsPage.model_validate(self.browser.evaluate(expression))
        except ValidationError as exc:
            raise AudreError("Reddit New feed source structure was not recognized") from exc
        mode = urlsplit(page.reload or "")
        if (
            mode.path != "/svc/shreddit/community-more-posts/new/"
            or parse_qs(mode.query).get("name", [""])[0].lower() != self.target.name
        ):
            raise AudreError("Required Reddit New ordering was not verified by source metadata")
        identifiers = {
            post.id
            for post in page.source.posts
            if post.subreddit.lower() == f"r/{self.target.name}"
        }
        if not identifiers and not page.empty:
            raise AudreError(
                "Required Reddit New feed lacks recognizable posts or verified empty state"
            )
        page.controls = [
            control for control in state.controls if control.token.split(":", 1)[0] in identifiers
        ]
        return page

    def open_comments(self, url: str | None = None) -> RedditCommentsPage:
        """Restore a verified source cursor and wait for the legacy comments listing."""
        self.view = "comments", self.comments_url(url)
        self.generation = self.browser.page_generation
        self.browser.navigate(self.view[1])
        self.ready("comments")
        self.browser.wait_visible("#siteTable", timeout_ms=self.deadline.timeout_ms())
        return self.comments()

    def comments(self) -> RedditCommentsPage:
        """Validate the community-wide listing and all source identifiers before processing it."""
        self.ready("comments")
        self.browser.wait_until(
            "document.readyState === 'complete'", timeout_ms=self.deadline.timeout_ms()
        )
        try:
            page = RedditCommentsPage.model_validate(self.browser.evaluate(self.comments_snapshot))
        except ValidationError as exc:
            raise AudreError(
                "Required Reddit comments feed source structure was not recognized"
            ) from exc
        if not page.listing or (not page.comments and not page.empty):
            raise AudreError("Required Reddit comments listing is not positively available")
        for item in page.comments:
            if (
                item.subreddit.lower() != self.target.name
                or re.fullmatch(r"t1_[a-z0-9]+", item.id) is None
                or self.target.post_id(item.url) is None
                or urlsplit(item.url).path.rstrip("/").rsplit("/", 1)[-1] != item.id[3:]
            ):
                raise AudreError(
                    "Reddit comments listing contains inconsistent source scope or identity"
                )
            if item.parent is not None and re.fullmatch(r"t[13]_[a-z0-9]+", item.parent) is None:
                raise AudreError("Reddit comments listing contains an invalid parent reference")
        for url in page.next_urls:
            self.comments_url(url)
        for url in page.previous_urls:
            previous = self.comments_url(url, direction="before")
            if not page.comments or parse_qs(urlsplit(previous).query).get("before") != [
                page.comments[0].id
            ]:
                raise AudreError("Reddit comments previous cursor contradicts the listing")
        return page
