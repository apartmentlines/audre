"""Serve minimal sanitized metadata documents captured from authenticated source pages."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Route

from audre.domain.contracts import JsonObject


class MetadataFixture:
    """Share real source shapes across offline parser and collection browser tests."""

    directory: Path = Path(__file__).parent / "fixtures" / "target_metadata"

    @classmethod
    def document(cls, site: str) -> JsonObject:
        """Load a fresh fixture so mutations remain isolated to the current test."""
        return json.loads((cls.directory / f"{site}_about.json").read_text())

    @classmethod
    def facebook_html(cls) -> str:
        """Expose source scripts with the same visible readiness and login markers as the page."""
        return (
            '<button aria-label="Account">Account</button><h1>Example community</h1>'
            + f'<script type="application/json">{json.dumps(cls.document("facebook"))}</script>'
        )

    @classmethod
    def reddit_route(cls, route: Route) -> bool:
        """Fulfill only the subreddit landing page and its metadata document."""
        path = urlsplit(route.request.url).path
        responses = {
            "/r/fixture/": (
                "text/html",
                '<shreddit-app user-logged-in="true">Account</shreddit-app>',
            ),
            "/r/fixture/about.json": ("application/json", json.dumps(cls.document("reddit"))),
        }
        response = responses.get(path)
        if response is None:
            return False
        content_type, body = response
        route.fulfill(content_type=content_type, body=body)
        return True
