"""Consume scoped Facebook page source and normal browser response fragments."""

from __future__ import annotations

from collections.abc import Callable
import hashlib

from audre.domain.errors import AudreError
from audre.domain.interfaces import CollectionBrowserOperations, ResponseMessages
from audre.sites.facebook_data import FacebookData
from audre.sites.traversal import TargetDeadline


class FacebookPage:
    """Consume transient page data and response fragments without capturing page artifacts."""

    snapshot: str = """() => {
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
    unavailable: str = """() => {
        if (document.querySelector('[role="feed"], [role="article"]')) return false;
        const text = document.body.innerText.toLowerCase();
        return ["this content isn't available right now", "this content isn't available at the moment"]
            .some(message => text.includes(message));
    }"""

    def __init__(self, browser: CollectionBrowserOperations, data: FacebookData) -> None:
        self.browser: CollectionBrowserOperations = browser
        self.data: FacebookData = data
        self.seen: set[str] = set()
        self.discovered: dict[str, None] = {}

    @staticmethod
    def navigate(
        browser: CollectionBrowserOperations,
        url: str,
        *,
        ready: Callable[[], None],
        deadline: TargetDeadline,
    ) -> None:
        """Require positive readiness; the enclosing read boundary owns all transient retries."""
        deadline.check()
        browser.navigate(url)
        ready()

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
