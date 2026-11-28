"""Exercise Reddit extraction and bounded loading through a real headless browser."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from threading import Event as Cancellation
from types import SimpleNamespace
from typing import cast
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from playwright.sync_api import Route

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.config.entities import EntityLoader, IdentityResolver, IdentityRule
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.contracts import AttemptId, Event, IdentityDefinition, JsonObject, RunId
from audre.domain.registry import Registry
from audre.domain.errors import AudreError, AuthenticationRequired
from audre.domain.interfaces import StepContext
from audre.sites.reddit import Reddit


class RedditFixture:
    """Serve nested source elements and two independent comment expansion mechanisms."""

    def __init__(self) -> None:
        self.authenticated = True
        self.events: list[Event] = []

    def emit(self, event: Event) -> None:
        """Retain only the collector's sanitized completion events."""
        self.events.append(event)

    @staticmethod
    def comment(identifier: str, depth: int, children: str = "") -> str:
        """Build source markup with distinct text and interface slots."""
        return (
            f'<shreddit-comment thingid="t1_{identifier}" postid="t3_abc" depth="{depth}" '
            f'permalink="/r/fixture/comments/abc/title/{identifier}/" '
            'created="2026-11-27T12:00:00+00:00">'
            f'<div slot="comment">Fixture comment {identifier}</div>'
            f'<div slot="actionRow">Vote Reply Share</div>{children}</shreddit-comment>'
        )

    def route(self, route: Route) -> None:
        """Keep every network request inside the local deterministic fixture."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.reddit.com":
            route.abort()
            return
        if not self.authenticated:
            route.fulfill(content_type="text/html", body='<input type="password">')
            return
        body = (
            '<shreddit-app user-logged-in="true">Account</shreddit-app>'
            '<shreddit-post id="t3_abc" subreddit-prefixed-name="r/fixture" '
            'permalink="/r/fixture/comments/abc/title/" post-title="Fixture title" '
            f'created-timestamp="{datetime.now(UTC).isoformat()}" author="fixture">'
            '<div slot="text-body">Fixture body</div></shreddit-post>'
        )
        if "/comments/" in location.path:
            nested = self.comment("c", 2)
            if location.path.endswith("/a/"):
                nested += self.comment("d", 2)
            body += "<shreddit-comment-tree>" + self.comment("a", 0, self.comment("b", 1, nested))
            if not location.path.endswith("/a/"):
                extra = self.comment("e", 0).replace('"', "&quot;")
                body += (
                    f"<button onclick=\"this.insertAdjacentHTML('beforebegin', '{extra}');"
                    'this.remove()">View more comments</button>'
                    '<a slot="more-comments-permalink" href="/r/fixture/comments/abc/title/a/">More replies</a>'
                )
            body += "</shreddit-comment-tree>"
        route.fulfill(content_type="text/html", body=body)


@pytest.mark.browser
def test_headless_nested_loading_bounds_and_authentication(tmp_path: Path) -> None:
    """Read text slots, expand comments, follow a continuation and preserve parent order."""
    Initializer().initialize()
    entity = EntityLoader(PathResolver().resolve().paths.config_dir).load("reddit_subreddits")
    entity.identity = IdentityDefinition(rule="fixture_ids", include_target=True)
    rules = Registry[IdentityRule]("identity rule")
    rules.register(
        "fixture_ids", lambda payload, target: f"fixture:{payload['kind']}:{payload['id']}"
    )
    fixture = RedditFixture()
    cancellation = Cancellation()
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "browser", PacingPolicy("fast")) as browser:
            browser._owned_page().route("**/*", fixture.route)
            context = cast(
                StepContext,
                SimpleNamespace(
                    entities={entity.name: entity},
                    identities=IdentityResolver(rules),
                    browsers={"reddit": browser},
                    run_id=RunId(value=uuid4()),
                    attempt_id=AttemptId(value=uuid4()),
                    profile="fixture",
                    cancellation=cancellation,
                    diagnostics=fixture,
                ),
            )
            settings: JsonObject = {
                "entity": entity.name,
                "max_posts_per_target": 1,
                "max_comments_per_post": 10,
                "max_scrolls_per_target": 0,
                "max_expansions_per_post": 2,
                "revisit_older_posts": 0,
            }
            records = Reddit().collect("https://www.reddit.com/r/fixture/", settings, context)
            by_id = {str(record.payload["id"]): record for record in records}
            assert len(records) == 6
            assert all(
                json.loads(record.source_identity)[1].startswith("fixture:") for record in records
            )
            assert by_id["t1_b"].source_parent_identity == by_id["t1_a"].source_identity
            assert by_id["t1_c"].source_parent_identity == by_id["t1_b"].source_identity
            assert by_id["t1_d"].source_parent_identity == by_id["t1_b"].source_identity
            assert by_id["t1_a"].payload["content"] == "Fixture comment a"
            assert fixture.events[0].details["expansions"] == 2
            settings["max_comments_per_post"] = 1
            settings["max_posts_per_target"] = 2
            settings["max_scrolls_per_target"] = 3
            bounded = Reddit().collect("https://www.reddit.com/r/fixture/", settings, context)
            assert len(bounded) == 2
            assert fixture.events[-1].details["expansions"] == 0
            assert fixture.events[-1].details["scrolls"] == 2
            fixture.authenticated = False
            with pytest.raises(AuthenticationRequired):
                Reddit().collect("https://www.reddit.com/r/fixture/", settings, context)
            cancellation.set()
            with pytest.raises(AudreError, match="cancelled"):
                Reddit().collect("https://www.reddit.com/r/fixture/", settings, context)
