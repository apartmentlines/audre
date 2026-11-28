"""Collect bounded Facebook group threads through the owning browser worker."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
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
from audre.domain.interfaces import CollectionBrowserOperations, ResponseMessages, StepContext
from audre.sites.collection import CollectionBounds, RecordNormalizer, SourceItem
from audre.sites.facebook_data import FacebookData, FacebookTarget
from audre.sites.login import FormLoginSite


class FacebookCollectionSettings(CollectionBounds):
    """Combine bounded site traversal with resolved entity and committed tracking inputs."""

    entity: Name
    since: AwareDatetime | None = None
    revisit_urls: list[str] = Field(default_factory=list, max_length=1000)


class FacebookPage:
    """Consume transient page data and response fragments without capturing page artifacts."""

    snapshot = """() => {
        const scripts = [...document.querySelectorAll('script[type="application/json"]')]
            .map(s => s.textContent)
            .filter(text => text.includes('"post_id"') || text.includes('"legacy_fbid"'));
        if (scripts.reduce((n,s)=>n+s.length,0) > 16777216)
            throw new Error('Facebook page data exceeds the parsing budget');
        return {
            scripts,
            links: [...document.querySelectorAll('a[href]')].map(a=>a.href)
                .filter(url=>/\\/groups\\/[^/]+\\/(posts|permalink)\\//.test(url))
        };
    }"""
    unavailable = """() => {
        if (document.querySelector('[role="feed"], [role="article"]')) return false;
        const text = document.body.innerText.toLowerCase();
        return ["this content isn't available right now", "this content isn't available at the moment"]
            .some(message => text.includes(message));
    }"""
    expansion_label = (
        ':text-matches("^(View (more|previous) comments|View .*repl(y|ies)|'
        '[0-9]+ repl(y|ies))$", "i")'
    )
    expansion = f'[role="button"]:visible:is({expansion_label}, :has({expansion_label}))'

    def __init__(self, browser: CollectionBrowserOperations, data: FacebookData) -> None:
        self.browser = browser
        self.data = data
        self.seen: set[str] = set()
        self.discovered: dict[str, None] = {}

    def read(self, responses: ResponseMessages | None = None) -> None:
        """Read each script once per navigation, then apply newer incremental responses."""
        snapshot = self.browser.evaluate(self.snapshot)
        if not isinstance(snapshot, dict):
            raise AudreError("Facebook page data was not recognized")
        scripts = snapshot.get("scripts")
        if isinstance(scripts, list):
            for source in scripts:
                if isinstance(source, str):
                    digest = hashlib.sha256(source.encode()).hexdigest()
                    if digest not in self.seen:
                        self.data.ingest(source)
                        self.seen.add(digest)
        if responses is not None:
            for source in responses.drain():
                self.data.ingest(source)
        self.discovered.update(dict.fromkeys(self.data.posts))
        links = snapshot.get("links")
        if isinstance(links, list):
            for url in links:
                if isinstance(url, str) and (identifier := self.data.target.post_id(url)):
                    self.discovered[identifier] = None

    def changed(self, before: int) -> None:
        """Allow finite loading time even when the selected pacing mode is fast."""
        try:
            self.browser.wait_until(
                f"document.querySelectorAll('[role=article]').length !== {before}",
                timeout_ms=3_000,
            )
        except BrowserTimeout:
            return

    def expansion_selector(self) -> str:
        """Use the active post dialog when Facebook also renders a background feed."""
        root = '[role="dialog"]:visible '
        return (
            root + self.expansion
            if self.browser.count('[role="dialog"]:visible')
            else self.expansion
        )


class FacebookCollector:
    """Keep source traversal separate from schema/identity ownership and publication."""

    def __init__(self, site: FormLoginSite) -> None:
        self.site = site

    @staticmethod
    def check(context: StepContext) -> None:
        """Check cancellation between bounded work units as well as paced browser actions."""
        if context.cancellation.is_set():
            raise AudreError("Collection cancelled", ErrorCategory.CANCELLATION)

    def ready(self, browser: CollectionBrowserOperations) -> None:
        """Separate expired authentication from unavailable target content."""
        if not self.site.authenticated(browser):
            raise AuthenticationRequired("Facebook session requires login")
        if browser.evaluate(FacebookPage.unavailable):
            raise AudreError("Facebook target content is unavailable")

    def collect(
        self, target: str, settings: JsonObject, context: StepContext
    ) -> list[CollectedRecord]:
        """Return validated temporary records; never write records or collection tracking."""
        try:
            options = FacebookCollectionSettings.model_validate(settings)
        except ValidationError as exc:
            raise ConfigurationError("Invalid Facebook collection settings") from exc
        if options.entity not in context.entities:
            raise ConfigurationError("Facebook collection entity is not resolved")
        entity = context.entities[options.entity]
        normalizer = RecordNormalizer(entity, context.identities)
        data = FacebookData(FacebookTarget(target))
        browser = context.browsers[self.site.name]
        page = FacebookPage(browser, data)
        self.check(context)
        browser.navigate(data.target.url)
        self.ready(browser)
        resolved_target = FacebookTarget(browser.url)
        if (
            data.target.identifier.isdecimal()
            and resolved_target.identifier != data.target.identifier
        ):
            raise AudreError("Facebook navigation left the requested group")
        data.target.identifier = resolved_target.identifier
        browser.wait_visible('[role="feed"]', timeout_ms=15_000)
        now = datetime.now(UTC)
        cutoff = options.cutoff(now, options.since)
        items: list[SourceItem] = []
        omitted = 0
        expansions = 0
        scrolls = 0
        with browser.capture_responses("https://www.facebook.com/api/graphql/") as responses:
            page.read(responses)
            stalled = 0
            for _ in range(options.max_scrolls_per_target):
                if (
                    len(page.discovered)
                    >= options.max_posts_per_target + options.revisit_older_posts
                ):
                    break
                self.check(context)
                before = len(page.discovered)
                articles = browser.count('[role="article"]')
                browser.scroll(1200)
                page.changed(articles)
                self.ready(browser)
                page.read(responses)
                scrolls += 1
                stalled = stalled + 1 if len(page.discovered) == before else 0
                if stalled >= 2:
                    break
        selected = self.select(data, list(page.discovered), options, cutoff)
        if not page.discovered:
            raise AudreError("Facebook feed did not expose recognizable posts")
        for identifier in selected:
            self.check(context)
            browser.navigate(data.target.post_url(identifier))
            self.ready(browser)
            if data.target.post_id(browser.url) != identifier:
                raise AudreError("Facebook post navigation left the requested target")
            browser.wait_visible('main, [role="main"]', timeout_ms=15_000)
            page.seen.clear()
            with browser.capture_responses("https://www.facebook.com/api/graphql/") as responses:
                page.read(responses)
                if identifier not in data.posts:
                    raise AudreError("Facebook post source structure was not recognized")
                for _ in range(options.max_expansions_per_post):
                    self.check(context)
                    thread, _ = data.thread(identifier, options.max_comments_per_post)
                    if len(thread) - 1 >= options.max_comments_per_post:
                        break
                    expansion = page.expansion_selector()
                    try:
                        browser.wait_visible(expansion, timeout_ms=3_000)
                    except BrowserTimeout:
                        break
                    before = browser.count('[role="article"]')
                    browser.click(f"{expansion} >> nth=0")
                    page.changed(before)
                    self.ready(browser)
                    page.read(responses)
                    expansions += 1
                thread, skipped = data.thread(identifier, options.max_comments_per_post)
                observed_at = datetime.now(UTC)
                items.extend(
                    item.model_copy(update={"observed_at": observed_at}) for item in thread
                )
                omitted += skipped
        records = normalizer.records(items, data.target.url, now)
        context.diagnostics.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="warning" if omitted else "info",
                operation="target_collection_completed",
                message="Bounded Facebook target read completed",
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

    @staticmethod
    def select(
        data: FacebookData,
        discovered: Sequence[str],
        options: FacebookCollectionSettings,
        cutoff: datetime,
    ) -> list[str]:
        """Include timestamp ties, unknown-dated posts and a bounded older-post revisit set."""
        recent: list[str] = []
        older: list[str] = []
        for identifier in discovered:
            posted = FacebookData.timestamp(data.posts.get(identifier, {}).get("posted_at"))
            (recent if posted is None or posted >= cutoff else older).append(identifier)
        revisits: list[str] = []
        for url in options.revisit_urls:
            identifier = data.target.post_id(url)
            if identifier is None:
                raise ConfigurationError("Facebook revisit URL must belong to the selected group")
            if identifier not in revisits and identifier not in recent:
                revisits.append(identifier)
        revisits.extend(identifier for identifier in older if identifier not in revisits)
        revisits = revisits[: min(options.revisit_older_posts, options.max_posts_per_target)]
        return recent[: options.max_posts_per_target - len(revisits)] + revisits
