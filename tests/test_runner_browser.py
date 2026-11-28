"""Run generated starter plans through actual headless browsers, extraction and publication."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from threading import get_ident
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Route
from sqlalchemy import select

from audre.browser.session import BrowserSession
from audre.config.credentials import Credentials
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.diagnostics.events import EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Outcome
from audre.plans.runner import RunService
from audre.storage.database import Database
from audre.storage.tables import RecordRow
from test_facebook_data import story
from test_reddit_collection import RedditFixture


@pytest.mark.browser
def test_starter_plans_publish_real_headless_fixture_extraction_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserve source hierarchy and stable identity through full sequential and parallel runs."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    reddit = RedditFixture()
    facebook = story()
    facebook["creation_time"] = int(datetime.now(UTC).timestamp())
    owners: dict[str, set[int]] = {}

    def route_source(route: Route) -> None:
        host = urlsplit(route.request.url).hostname
        if host == "www.reddit.com":
            reddit.route(route)
        elif host == "www.facebook.com":
            route.fulfill(
                content_type="text/html",
                body=(
                    '<button aria-label="Account">Account</button><main>'
                    '<div role="feed"><div role="article">Fixture post</div></div>'
                    f'<script type="application/json">{json.dumps({"data": {"node": facebook}})}</script></main>'
                ),
            )
        else:
            route.abort()

    launch = BrowserSession._launch

    def routed_launch(browser: BrowserSession) -> None:
        assert browser.headless
        launch(browser)
        owners.setdefault(browser.directory.name, set()).add(get_ident())
        browser._owned_page().route("**/*", route_source)

    monkeypatch.setattr(BrowserSession, "_launch", routed_launch)
    targets = {
        "facebook": "https://www.facebook.com/groups/123/",
        "reddit": "https://www.reddit.com/r/fixture/",
    }
    for name, target in targets.items():
        path = setup.paths.config_dir / "plans" / f"collect_{name}.toml"
        path.write_text(
            path.read_text()
            .replace("targets = []", f"targets = {json.dumps([target])}")
            .replace("max_posts_per_target = 20", "max_posts_per_target = 1")
            .replace("max_scrolls_per_target = 5", "max_scrolls_per_target = 0")
            .replace("max_expansions_per_post = 20", "max_expansions_per_post = 0")
        )
    profile = setup.paths.config_dir / "profiles" / "default.toml"
    profile.write_text(profile.read_text().replace('pacing = "human"', 'pacing = "fast"'))
    database = Database(setup.paths.database_url(setup.settings))
    try:
        service = RunService(setup, Credentials({}), EventWriter(database, SecretRedactor()))
        first = service.run("default")
        assert first.run.outcome == Outcome.SUCCEEDED, first
        profile.write_text(
            profile.read_text().replace(
                'execution_mode = "sequential"', 'execution_mode = "parallel"'
            )
        )
        second = service.run("default")
        assert second.run.outcome == Outcome.SUCCEEDED, second
        assert all(
            result.publication and result.publication.inserted == 0 for result in second.attempts
        )
        assert all(len(threads) == 2 for threads in owners.values())
        with database.read() as session:
            records = list(session.scalars(select(RecordRow)))
            assert len(records) >= 8
            by_id = {record.id: record for record in records}
            assert {record.entity for record in records} == {"facebook_groups", "reddit_subreddits"}
            for record in records:
                if record.parent_id is not None:
                    assert by_id[record.parent_id].source_identity == record.source_parent_identity
                    assert by_id[record.parent_id].entity == record.entity
    finally:
        database.close()
