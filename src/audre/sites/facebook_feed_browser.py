"""Read verified Facebook group feeds using only the owned browser and its source responses."""

from __future__ import annotations

from contextlib import ExitStack
from collections.abc import Callable
import hashlib
import json
from time import monotonic
from typing import Self
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import TimeoutError as BrowserTimeout

from audre.domain.errors import AudreError, AuthenticationRequired, ErrorCategory
from audre.domain.interfaces import CollectionBrowserOperations, ResponseMessages
from audre.sites.facebook_data import FacebookTarget
from audre.sites.facebook_feeds import FacebookFeedBatch, FacebookFeedData, FacebookFeedMode
from audre.sites.facebook_page import FacebookPage
from audre.sites.recovery import ReadRecovery
from audre.diagnostics.logging import EventLogging
from audre.sites.login import FormLoginSite
from audre.sites.traversal import TargetDeadline


class FacebookFeedBrowser:
    """Separate normal view navigation, captured source pages and positive end-of-feed evidence."""

    snapshot: str = """() => {
        const visible = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
        const feeds = [...document.querySelectorAll('[role="feed"]')].filter(visible);
        if (feeds.length !== 1) throw new Error('Facebook active group feed is ambiguous or missing');
        const scripts = [...document.querySelectorAll('script[type="application/json"]')]
            .map(e=>e.textContent).filter(text=>text.includes('group_feed'));
        if (scripts.reduce((n,s)=>n+s.length,0) > 16777216)
            throw new Error('Facebook feed source exceeds the parsing budget');
        const terminal = [...feeds[0].querySelectorAll('div,span,p')].filter(visible)
            .some(e=>e.children.length === 0 && ['No posts yet','No more posts'].includes(e.textContent.trim()));
        return {scripts, terminal};
    }"""
    content_signature: str = """() => {
        const text = document.querySelector('[role=feed]')?.innerText || '';
        if (text.length > 16777216) throw new Error('Facebook feed text exceeds parsing budget');
        let hash = 2166136261;
        for (let n=0; n<text.length; n++) hash = Math.imul(hash ^ text.charCodeAt(n), 16777619);
        return hash;
    }"""

    def __init__(
        self,
        browser: CollectionBrowserOperations,
        site: FormLoginSite,
        target: FacebookTarget,
        deadline: TargetDeadline,
        check: Callable[[], None] | None = None,
    ) -> None:
        self.browser: CollectionBrowserOperations = browser
        self.site: FormLoginSite = site
        self.target: FacebookTarget = target
        self.requested: str = target.url
        self.deadline: TargetDeadline = deadline
        self.check: Callable[[], None] = check or deadline.check
        self.stack: ExitStack[bool | None] = ExitStack()
        self.responses: ResponseMessages | None = None
        self.data: FacebookFeedData | None = None
        self.mode: FacebookFeedMode | None = None
        self.seen: set[str] = set()
        self.last: FacebookFeedBatch | None = None
        self.true_end: bool = False

    def __enter__(self) -> Self:
        """Own each initial-page capture until the feed read completes or unwinds."""
        return self

    def __exit__(self, *args: object) -> None:
        """Release transient response capture on success and failure."""
        self.stack.close()
        self.responses = None

    def ready(self) -> None:
        """Require a visible selected group feed and positive account state, including after scrolls."""
        self.deadline.check()
        location = urlsplit(self.browser.url)
        if location.netloc == "www.facebook.com" and any(
            path in location.path for path in (*self.site.challenge_paths, "/login")
        ):
            raise AuthenticationRequired("Facebook session requires login", site=self.site.name)
        paths = {
            urlsplit(self.requested).path.rstrip("/"),
            urlsplit(self.target.url).path.rstrip("/"),
        }
        if (
            location.scheme != "https"
            or location.netloc != "www.facebook.com"
            or location.path.rstrip("/") not in paths
            or parse_qs(location.query).get("sorting_setting") != [self.mode]
        ):
            raise AudreError("Facebook feed navigation left its required group or sort view")
        self.browser.wait_visible(
            '[role="feed"]:visible, ' + self.site.password_selector,
            timeout_ms=self.deadline.timeout_ms(),
        )
        self.site.require_authenticated(self.browser, timeout_ms=self.deadline.timeout_ms())
        if self.browser.evaluate(FacebookPage.unavailable):
            raise AudreError("Required Facebook group feed is unavailable")
        self.browser.wait_visible('[role="feed"]:visible', timeout_ms=self.deadline.timeout_ms())

    def open(self, mode: FacebookFeedMode) -> FacebookFeedBatch:
        """Select a normal sorted-view URL and verify its returned source section header."""
        return ReadRecovery(
            self.browser,
            self.deadline,
            self.check,
            EventLogging.event,
            site="facebook",
            target=self.target.url,
            source_id=mode,
            fresh_page=False,
        ).run(lambda browser: self._open(mode))

    def _open(self, mode: FacebookFeedMode) -> FacebookFeedBatch:
        """Detach failed captures before recovery and bind a new capture before navigation."""
        self.stack.close()
        self.responses = None
        try:
            self.responses = self.stack.enter_context(
                self.browser.capture_responses("https://www.facebook.com/api/graphql/")
            )
            return self.read_open(mode)
        except BaseException:
            self.stack.close()
            self.responses = None
            raise

    def read_open(self, mode: FacebookFeedMode) -> FacebookFeedBatch:
        """Recreate all feed parsing state for a verified initial-page retry."""
        if self.responses is None:
            raise AudreError("Facebook feed requires active source response capture")
        self.deadline.check()
        self.responses.reset()
        self.mode = mode
        self.data = FacebookFeedData(self.target, mode)
        self.seen.clear()
        self.last = None
        self.true_end = False
        FacebookPage.navigate(
            self.browser,
            f"{self.target.url}?sorting_setting={mode}",
            ready=self.ready,
            deadline=self.deadline,
        )
        return self.read()

    def read(self) -> FacebookFeedBatch:
        """Wait for complete indexed pages without interpreting an absent loader as exhaustion."""
        if self.data is None or self.responses is None:
            raise AudreError("Facebook required feed is not open")
        self.ready()
        expires = monotonic() + self.deadline.timeout_ms() / 1000
        while True:
            self.deadline.check()
            if monotonic() >= expires:
                raise AudreError(
                    "Facebook feed source stream did not complete in time", ErrorCategory.TRANSIENT
                )
            snapshot = self.browser.evaluate(self.snapshot)
            if not isinstance(snapshot, dict):
                raise AudreError("Facebook feed page source is not recognized")
            scripts = snapshot.get("scripts")
            if not isinstance(scripts, list):
                raise AudreError("Facebook feed page scripts are not recognized")
            for source in scripts:
                if not isinstance(source, str):
                    raise AudreError("Facebook feed script is invalid")
                digest = hashlib.sha256(source.encode()).hexdigest()
                if digest not in self.seen:
                    self.data.ingest(source)
                    self.seen.add(digest)
            for source in self.responses.drain():
                self.data.ingest(source)
            if self.data.pending is None and self.data.completed:
                self.last = self.data.completed.popleft()
            if self.data.pending is None and self.last is not None:
                self.true_end = snapshot.get("terminal") is True and not self.last.has_next_page
                if not self.last.entries and not self.true_end and not self.last.has_next_page:
                    raise AudreError(
                        "Facebook feed lacks recognizable discussions or verified empty state"
                    )
                return self.last
            self.browser.wait_until(
                "() => new Promise(resolve=>setTimeout(()=>resolve(true),100))",
                timeout_ms=self.deadline.timeout_ms(1000),
            )

    @property
    def has_buffered_page(self) -> bool:
        """Expose complete preloaded pages without forcing another scroll or flattening their order."""
        return self.data is not None and bool(self.data.completed)

    def advance(self) -> bool:
        """Pace scrolling toward the loader and charge stalls only after reaching it."""
        self.deadline.check()
        if self.last is None:
            raise AudreError("Facebook feed has no completed source page")
        if not self.last.has_next_page:
            raise AudreError("Facebook feed ended before verified coverage or true exhaustion")
        distance = self.browser.evaluate(
            "Math.max(0,document.documentElement.scrollHeight-innerHeight-scrollY)"
        )
        if not isinstance(distance, (int, float)) or isinstance(distance, bool):
            raise AudreError("Facebook feed scroll position is not recognized")
        reached_loader = distance <= 1600
        before = self.browser.evaluate(self.content_signature)
        self.browser.scroll(min(1600, max(600, int(distance))))
        if reached_loader:
            try:
                self.browser.wait_until(
                    "() => (" + self.content_signature + ")() !== " + json.dumps(before),
                    timeout_ms=self.deadline.timeout_ms(4000),
                )
            except BrowserTimeout:
                self.deadline.check()
        return reached_loader
