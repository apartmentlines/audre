"""Collect bounded Reddit threads through the shared worker-owned browser facade."""

from __future__ import annotations

from datetime import UTC, datetime

from playwright.sync_api import TimeoutError as BrowserTimeout
from pydantic import AwareDatetime, Field, ValidationError

from audre.domain.contracts import CollectedRecord, Event, JsonObject, Name
from audre.domain.errors import (
    AudreError,
    AuthenticationRequired,
    ConfigurationError,
    ErrorCategory,
)
from audre.domain.interfaces import CollectionBrowserOperations, StepContext
from audre.sites.collection import CollectionBounds, RecordNormalizer, SourceItem
from audre.sites.login import FormLoginSite
from audre.sites.reddit_data import RedditData, RedditTarget


class RedditCollectionSettings(CollectionBounds):
    """Use committed source-time overlap and bounded older-post revisit inputs."""

    entity: Name
    since: AwareDatetime | None = None
    revisit_urls: list[str] = Field(default_factory=list, max_length=1000)


class RedditPage:
    """Read source fields separately from voting, moderation and account interface text."""

    snapshot = """() => {
        const posts = [...document.querySelectorAll('shreddit-post')];
        const comments = [...document.querySelectorAll('shreddit-comment')];
        if (posts.length > 2000 || comments.length > 20000)
            throw new Error('Reddit page exceeds the parsing budget');
        const own = (e, selector, tag) => [...e.querySelectorAll(selector)]
            .find(c => c.closest(tag) === e);
        const data = {
            posts: posts.map(e => ({
                id:e.getAttribute('id'), subreddit:e.getAttribute('subreddit-prefixed-name'),
                url:e.getAttribute('permalink'), title:e.getAttribute('post-title'),
                body:own(e, 'div[slot="text-body"]', 'shreddit-post')?.textContent.trim() ?? null,
                posted:e.getAttribute('created-timestamp'), author:e.getAttribute('author')
            })),
            comments: comments.map(e => ({
                id:e.getAttribute('thingid'), post:e.getAttribute('postid'),
                parent:e.parentElement.closest('shreddit-comment')?.getAttribute('thingid') ?? null,
                depth:e.hasAttribute('depth') ? Number(e.getAttribute('depth')) : null,
                url:e.getAttribute('permalink'),
                body:own(e, '[slot="comment"]', 'shreddit-comment')?.textContent.trim() ?? null,
                posted:e.getAttribute('created'), author:e.getAttribute('author')
            })),
            continuations:[...document.querySelectorAll('a[slot="more-comments-permalink"]')]
                .map(e=>e.href)
        };
        if (JSON.stringify(data).length > 16777216)
            throw new Error('Reddit page exceeds the parsing budget');
        return data;
    }"""
    expansion = (
        "shreddit-comment-tree button:visible:text-matches("
        '"^(View more comments|Load more comments|More replies|View [0-9]+ more repl(y|ies))$", "i")'
    )
    unavailable = """() => {
        if (document.querySelector('shreddit-post')) return false;
        const text = document.body.innerText.toLowerCase();
        return ['this community is private', 'this community has been banned',
            'this community has been restricted', 'page not found',
            'you\u2019ve been blocked by network security'].some(x=>text.includes(x));
    }"""

    @staticmethod
    def changed(browser: CollectionBrowserOperations, selector: str, before: int) -> None:
        """Wait for finite lazy loading without making a timeout claim completeness."""
        try:
            browser.wait_until(
                f"document.querySelectorAll('{selector}').length !== {before}", timeout_ms=3000
            )
        except BrowserTimeout:
            return


class RedditCollector:
    """Separate Reddit navigation from shared record identity, validation and publication."""

    def __init__(self, site: FormLoginSite) -> None:
        self.site = site

    @staticmethod
    def check(context: StepContext) -> None:
        """Check cancellation between every bounded traversal unit."""
        if context.cancellation.is_set():
            raise AudreError("Collection cancelled", ErrorCategory.CANCELLATION)

    def ready(self, browser: CollectionBrowserOperations) -> None:
        """Distinguish inaccessible content from a lost authenticated session."""
        if not self.site.authenticated(browser):
            raise AuthenticationRequired("Reddit session requires login")
        if browser.evaluate(RedditPage.unavailable):
            raise AudreError("Reddit target content is unavailable")

    @staticmethod
    def select(data: RedditData, options: RedditCollectionSettings, cutoff: datetime) -> list[str]:
        """Include timestamp ties, unknown dates and reserved bounded older-thread revisits."""
        recent: list[str] = []
        older: list[str] = []
        for identifier, post in data.posts.items():
            posted = data.timestamp(post.posted)
            (recent if posted is None or posted >= cutoff else older).append(identifier)
        revisits: list[str] = []
        for url in options.revisit_urls:
            identifier = data.target.post_id(url)
            if identifier is None:
                raise ConfigurationError("Reddit revisit URL must belong to the selected subreddit")
            if identifier not in recent and identifier not in revisits:
                revisits.append(identifier)
        revisits.extend(identifier for identifier in older if identifier not in revisits)
        revisits = revisits[: min(options.revisit_older_posts, options.max_posts_per_target)]
        return recent[: options.max_posts_per_target - len(revisits)] + revisits

    def discover(
        self, data: RedditData, options: RedditCollectionSettings, context: StepContext
    ) -> int:
        """Scroll the subreddit feed until its discovery budget or two stalled loads."""
        browser = context.browsers[self.site.name]
        browser.navigate(data.target.url)
        self.ready(browser)
        if RedditTarget(browser.url).name != data.target.name:
            raise AudreError("Reddit navigation left the requested subreddit")
        browser.wait_visible("shreddit-post", timeout_ms=15000)
        data.consume(browser.evaluate(RedditPage.snapshot))
        scrolls = 0
        stalled = 0
        for _ in range(options.max_scrolls_per_target):
            if len(data.posts) >= options.max_posts_per_target + options.revisit_older_posts:
                break
            self.check(context)
            before = len(data.posts)
            count = browser.count("shreddit-post")
            browser.scroll(1200)
            RedditPage.changed(browser, "shreddit-post", count)
            self.ready(browser)
            data.consume(browser.evaluate(RedditPage.snapshot))
            scrolls += 1
            stalled = stalled + 1 if len(data.posts) == before else 0
            if stalled >= 2:
                break
        if not data.posts:
            raise AudreError("Reddit feed did not expose recognizable posts")
        return scrolls

    def read_thread(
        self,
        identifier: str,
        data: RedditData,
        options: RedditCollectionSettings,
        context: StepContext,
    ) -> tuple[list[SourceItem], int, int]:
        """Expand only comment-loading controls and scoped continuation permalinks."""
        browser = context.browsers[self.site.name]
        post = data.posts.get(identifier)
        url = (
            data.target.source_url(post.url, identifier)
            if post
            else f"{data.target.url}comments/{identifier[3:]}/"
        )
        browser.navigate(url)
        self.ready(browser)
        if data.target.post_id(browser.url) != identifier:
            raise AudreError("Reddit navigation left the requested thread")
        browser.wait_visible("shreddit-post", timeout_ms=15000)
        data.consume(browser.evaluate(RedditPage.snapshot), expected_post=identifier)
        visited = {url}
        expansions = 0
        for _ in range(options.max_expansions_per_post):
            self.check(context)
            items, _ = data.thread(identifier, options.max_comments_per_post)
            if len(items) - 1 >= options.max_comments_per_post:
                break
            if browser.count(RedditPage.expansion):
                before = browser.count("shreddit-comment")
                browser.click(f"{RedditPage.expansion} >> nth=0")
                RedditPage.changed(browser, "shreddit-comment", before)
            else:
                links = [
                    data.target.source_url(link, identifier)
                    for link in data.continuations
                    if data.target.post_id(link) == identifier
                ]
                continuation = next((link for link in links if link not in visited), None)
                if continuation is None:
                    break
                visited.add(continuation)
                browser.navigate(continuation)
            self.ready(browser)
            if data.target.post_id(browser.url) != identifier:
                raise AudreError("Reddit expansion left the requested thread")
            data.consume(browser.evaluate(RedditPage.snapshot), expected_post=identifier)
            expansions += 1
        items, omitted = data.thread(identifier, options.max_comments_per_post)
        observed = datetime.now(UTC)
        return (
            [item.model_copy(update={"observed_at": observed}) for item in items],
            omitted,
            expansions,
        )

    def collect(
        self, target: str, settings: JsonObject, context: StepContext
    ) -> list[CollectedRecord]:
        """Return schema-validated temporary records with explicit bounded-coverage diagnostics."""
        try:
            options = RedditCollectionSettings.model_validate(settings)
        except ValidationError as exc:
            raise ConfigurationError("Invalid Reddit collection settings") from exc
        if options.entity not in context.entities:
            raise ConfigurationError("Reddit collection entity is not resolved")
        self.check(context)
        data = RedditData(RedditTarget(target))
        scrolls = self.discover(data, options, context)
        now = datetime.now(UTC)
        selected = self.select(data, options, options.cutoff(now, options.since))
        items: list[SourceItem] = []
        omitted = expansions = 0
        for identifier in selected:
            self.check(context)
            thread, skipped, expanded = self.read_thread(identifier, data, options, context)
            items.extend(thread)
            omitted += skipped
            expansions += expanded
        entity = context.entities[options.entity]
        records = RecordNormalizer(entity, context.identities).records(items, data.target.url, now)
        context.diagnostics.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="warning" if omitted else "info",
                operation="target_collection_completed",
                message="Bounded Reddit target read completed",
                run_id=context.run_id,
                attempt_id=context.attempt_id,
                profile=context.profile,
                site=self.site.name,
                entities=[entity.name],
                details={
                    "target": data.target.url,
                    "posts": len(selected),
                    "records": len(records),
                    "comments_not_selected": omitted,
                    "scrolls": scrolls,
                    "expansions": expansions,
                    "coverage": "bounded ranked UI sample; completeness not guaranteed",
                },
            )
        )
        return records
