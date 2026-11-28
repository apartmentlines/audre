"""Exercise bounded collection through real headless browser actions and response parsing."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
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
from audre.config.entities import EntityLoader, IdentityResolver
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.contracts import AttemptId, Event, RunId
from audre.domain.errors import AudreError, AuthenticationRequired, ConfigurationError
from audre.domain.interfaces import StepContext
from audre.sites.facebook import Facebook
from audre.sites.facebook_collection import FacebookCollector, FacebookCollectionSettings
from audre.sites.facebook_data import FacebookData, FacebookTarget
from test_facebook_data import comment, story


class FixtureEvents:
    """Retain sanitized event contracts separately from temporary collection values."""

    def __init__(self) -> None:
        self.events: list[Event] = []

    def emit(self, event: Event) -> None:
        """Collect the actual site event without creating published records."""
        self.events.append(event)


def test_timestamp_ties_unknown_dates_and_older_thread_revisits() -> None:
    """Select recent and tied posts plus bounded older threads that may have new replies."""
    now = datetime(2026, 11, 28, tzinfo=UTC)
    cutoff = now - timedelta(days=2)
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    for identifier, posted in (
        ("10", now),
        ("11", cutoff),
        ("12", None),
        ("13", now - timedelta(days=30)),
    ):
        source = story(identifier)
        source["creation_time"] = int(posted.timestamp()) if posted else None
        sections = FacebookData.object(source["comet_sections"])
        sections.pop("feedback")
        data.consume(source)
    options = FacebookCollectionSettings(
        entity="facebook_groups",
        max_posts_per_target=4,
        revisit_older_posts=1,
        revisit_urls=[data.target.post_url("13"), data.target.post_url("13")],
    )
    assert FacebookCollector.select(data, ["10", "11", "12", "13"], options, cutoff) == [
        "10",
        "11",
        "12",
        "13",
    ]
    options.revisit_older_posts = 0
    assert FacebookCollector.select(data, ["10", "11", "12", "13"], options, cutoff) == [
        "10",
        "11",
        "12",
    ]
    options.revisit_urls = ["https://www.facebook.com/groups/456/posts/13/"]
    with pytest.raises(ConfigurationError, match="selected group"):
        FacebookCollector.select(data, ["10"], options, cutoff)


@pytest.mark.browser
def test_headless_facebook_collection_and_expired_session(tmp_path: Path) -> None:
    """Follow a post, expand a reply, preserve its direct parent, and reject expired login."""
    Initializer().initialize()
    entity = EntityLoader(PathResolver().resolve().paths.config_dir).load("facebook_groups")
    source = story()
    source["creation_time"] = int(datetime.now(UTC).timestamp())
    state = {"authenticated": True, "expansions": 0}

    def route_source(route: Route) -> None:
        location = urlsplit(route.request.url)
        if location.hostname != "www.facebook.com":
            route.abort()
            return
        if location.path == "/api/graphql/":
            state["expansions"] += 1
            route.fulfill(
                content_type="application/json",
                body=json.dumps(
                    {
                        "data": {
                            "node": {
                                "id": "feedback:10",
                                "comments": {
                                    "edges": [
                                        {"node": comment("23", "22", 3)},
                                    ]
                                },
                            }
                        },
                    }
                ),
            )
            return
        if not state["authenticated"]:
            route.fulfill(content_type="text/html", body='<main><input type="password"></main>')
            return
        route.fulfill(
            content_type="text/html",
            body=(
                '<html><body><button aria-label="Account">Account</button><main>'
                '<div role="feed"><div role="article">Fixture article</div></div>'
                '<button role="button" id="expand" onclick="fetch(\'/api/graphql/\',{method:\'POST\'})'
                ".then(r=>r.text()).then(()=>{document.querySelector('main').insertAdjacentHTML("
                "'beforeend','<div role=article>Fixture reply</div>');this.remove()})\">"
                "<span>View more comments</span></button>"
                f'<script type="application/json">{json.dumps({"data": {"node": source}})}</script>'
                "</main></body></html>"
            ),
        )

    events = FixtureEvents()
    cancellation = Cancellation()
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "browser", PacingPolicy("fast")) as browser:
            browser._owned_page().route("**/*", route_source)
            context = cast(
                StepContext,
                SimpleNamespace(
                    entities={entity.name: entity},
                    identities=IdentityResolver(),
                    browsers={"facebook": browser},
                    run_id=RunId(value=uuid4()),
                    attempt_id=AttemptId(value=uuid4()),
                    profile="fixture",
                    cancellation=cancellation,
                    diagnostics=events,
                ),
            )
            settings = {
                "entity": entity.name,
                "max_posts_per_target": 1,
                "max_scrolls_per_target": 0,
                "max_expansions_per_post": 2,
                "max_comments_per_post": 5,
                "revisit_older_posts": 0,
            }
            records = Facebook().collect("https://www.facebook.com/groups/123/", settings, context)
            assert len(records) == 5
            by_id = {str(record.payload["id"]): record for record in records}
            assert by_id["23"].source_parent_identity == by_id["22"].source_identity
            assert by_id["22"].source_parent_identity == by_id["21"].source_identity
            assert by_id["21"].source_parent_identity == by_id["20"].source_identity
            assert by_id["20"].source_parent_identity == by_id["10"].source_identity
            assert state["expansions"] == 1
            assert len(events.events) == 1
            assert events.events[0].details["records"] == 5
            assert events.events[0].details["expansions"] == 1
            state["authenticated"] = False
            with pytest.raises(AuthenticationRequired):
                Facebook().collect("https://www.facebook.com/groups/123/", settings, context)
            cancellation.set()
            with pytest.raises(AudreError, match="cancelled"):
                Facebook().collect("https://www.facebook.com/groups/123/", settings, context)
