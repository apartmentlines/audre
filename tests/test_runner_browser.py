"""Run generated starter plans through actual headless browsers, extraction and publication."""

from __future__ import annotations

from datetime import datetime

import json
from threading import get_ident
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Route
from sqlalchemy import select
from mcp.server.mcpserver.exceptions import ToolError

from audre.browser.session import BrowserSession
from audre.config.credentials import Credentials
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.config.rate_limits import RateLimitOverride
from audre.diagnostics.events import EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Outcome
from audre.domain.queries import RecordQuery
from audre.domain.event_queries import EventQuery, StatusPageQuery
from audre.mcp.observations import ObservationTools
from audre.plans.runner import RunService
from audre.sites.traversal import CollectionAttempt
from audre.storage.database import Database
from audre.storage.tables import FeedTrackingRow, PublicationRow, RecordRow, TargetResolutionRow
from audre.users.service import UserService
from .metadata_support import MetadataFixture
from .test_facebook_retrieval import FacebookRetrievalFixture
from .test_reddit_retrieval import RedditRetrievalFixture


@pytest.mark.browser
def test_two_targets_share_browser_and_cooldown_without_losing_empty_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty complete targets commit separately while the second target owns cooldown recovery."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.rate_limits.sites["reddit"] = RateLimitOverride(
        initial_cooldown_seconds=0.1,
        max_cooldown_seconds=0.2,
        jitter_fraction=0,
        server_margin_seconds=0,
    )
    fixture = RedditRetrievalFixture()
    fixture.mode = "empty"
    targets = [fixture.target, "https://www.reddit.com/r/second/"]
    plan = setup.paths.config_dir / "plans" / "collect_reddit.toml"
    plan.write_text(plan.read_text().replace("targets = []", f"targets = {json.dumps(targets)}"))
    profile = setup.paths.config_dir / "profiles" / "default.toml"
    profile.write_text(
        profile.read_text()
        .replace('["collect_facebook", "collect_reddit"]', '["collect_reddit"]')
        .replace('pacing = "human"', 'pacing = "fast"')
    )
    launches: list[BrowserSession] = []
    throttled = False
    launch = BrowserSession.launch

    def route_source(route: Route) -> None:
        nonlocal throttled
        if urlsplit(route.request.url).path == "/r/second/":
            route.fulfill(
                content_type="text/html",
                body='<shreddit-app user-logged-in="true">Account</shreddit-app>',
            )
            return
        if urlsplit(route.request.url).path == "/r/second/about.json":
            metadata = MetadataFixture.document("reddit")
            data = metadata["data"]
            assert isinstance(data, dict)
            data.update(display_name="second", url="/r/second/", name="t5_second")
            route.fulfill(content_type="application/json", body=json.dumps(metadata))
            return
        if "/r/second/new/" in route.request.url and not throttled:
            throttled = True
            route.fulfill(status=429, body="")
            return
        if "/r/second/new/" in route.request.url:
            route.fulfill(
                content_type="text/html",
                body=(
                    '<shreddit-app user-logged-in="true">Account</shreddit-app>'
                    + '<shreddit-feed reload-url="/svc/shreddit/community-more-posts/new/?name=second">'
                    + '<p class="noresults">No posts</p></shreddit-feed>'
                ),
            )
            return
        fixture.route(route)

    def routed_launch(browser: BrowserSession) -> None:
        launch(browser)
        launches.append(browser)
        browser.owned_page().context.route("**/*", route_source)

    monkeypatch.setattr(BrowserSession, "launch", routed_launch)
    database = Database(setup.paths.database_url(setup.settings))
    try:
        writer = EventWriter(database, SecretRedactor())
        result = RunService(setup, Credentials({}), writer).run("default")
        assert result.run.outcome == Outcome.SUCCEEDED, result
        assert len(launches) == 1 and throttled
        assert result.attempts[0].publication_counts == {
            "publications": 2,
            "inserted": 0,
            "updated": 0,
            "unchanged": 0,
            "skipped": 0,
        }
        with database.read() as session:
            assert len(list(session.scalars(select(PublicationRow)))) == 2
            tracking = list(session.scalars(select(FeedTrackingRow)))
            assert len(tracking) == 4
            assert {row.target for row in tracking} == set(targets)
            assert len({row.last_completed_run for row in tracking}) == 1
        from audre.diagnostics.queries import DiagnosticQueries

        events = DiagnosticQueries(database).events(
            EventQuery(
                run_id=result.run.id.value,
                operations=["rate_limit.wait"],
                tail="all",
            )
        )
        assert events.events
        assert all(
            event["attempt_id"] == str(result.attempts[0].targets[1].attempt.id.value)
            for event in events.events
        )
    finally:
        database.close()


@pytest.mark.browser
def test_starter_plans_publish_real_headless_fixture_extraction_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserve source hierarchy and stable identity through full sequential and parallel runs."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.execution.max_attempts = 1
    setup.settings.rate_limits.sites["reddit"] = RateLimitOverride(
        initial_cooldown_seconds=0.1,
        max_cooldown_seconds=0.2,
        jitter_fraction=0,
        server_margin_seconds=0,
    )
    reddit = RedditRetrievalFixture()
    facebook = FacebookRetrievalFixture()

    def fixed_attempt(instant: datetime) -> CollectionAttempt:
        """Keep both site fixtures on the same collection start time."""
        del instant
        return CollectionAttempt(reddit.now)

    monkeypatch.setattr("audre.plans.runner.CollectionAttempt", fixed_attempt)
    owners: dict[str, set[int]] = {}
    throttle = False
    throttled = 0

    def route_source(route: Route) -> None:
        nonlocal throttled
        host = urlsplit(route.request.url).hostname
        if host == "www.reddit.com":
            if (
                throttle
                and "/comments/other/" in urlsplit(route.request.url).path
                and throttled < 2
            ):
                throttled += 1
                route.fulfill(status=429, body="")
                return
            reddit.route(route)
        elif host == "www.facebook.com":
            facebook.route(route)
        else:
            route.abort()

    launch = BrowserSession.launch

    def routed_launch(browser: BrowserSession) -> None:
        assert browser.headless
        launch(browser)
        owners.setdefault(browser.directory.name, set()).add(get_ident())
        browser.owned_page().context.route("**/*", route_source)

    monkeypatch.setattr(BrowserSession, "launch", routed_launch)
    targets = {
        "facebook": "https://www.facebook.com/groups/123/",
        "reddit": "https://www.reddit.com/r/fixture/",
    }
    for name, target in targets.items():
        path = setup.paths.config_dir / "plans" / f"collect_{name}.toml"
        path.write_text(
            path.read_text()
            .replace("targets = []", f"targets = {json.dumps([target])}")
            .replace("recent_activity_posts = 25", "recent_activity_posts = 3")
        )
    profile = setup.paths.config_dir / "profiles" / "default.toml"
    profile.write_text(profile.read_text().replace('pacing = "human"', 'pacing = "fast"'))
    database = Database(setup.paths.database_url(setup.settings))
    try:
        service = RunService(setup, Credentials({}), EventWriter(database, SecretRedactor()))
        reddit.mode = "disappeared"
        facebook.mode = "mode-loss"
        failed = service.run("default")
        assert failed.run.outcome == Outcome.FAILED
        assert all(item.attempt.outcome == Outcome.FAILED for item in failed.attempts)
        with database.read() as session:
            for table in (RecordRow, PublicationRow, FeedTrackingRow, TargetResolutionRow):
                assert session.scalar(select(table)) is None
        reddit.mode, reddit.comments_visits = "success", 0
        facebook.reset("normal")
        throttle = True
        first = service.run("default")
        assert first.run.outcome == Outcome.SUCCEEDED, first
        assert throttled == 2
        profile.write_text(
            profile.read_text().replace(
                'execution_mode = "sequential"', 'execution_mode = "parallel"'
            )
        )
        second = service.run("default")
        assert second.run.outcome == Outcome.SUCCEEDED, second
        assert all(
            target.publication and target.publication.inserted == 0
            for result in second.attempts
            for target in result.targets
        )
        assert all(len(threads) == 2 for threads in owners.values())
        with database.read() as session:
            records = list(session.scalars(select(RecordRow)))
            assert len(records) == 17
            tracking = list(session.scalars(select(FeedTrackingRow)))
            assert len(tracking) == 3
            assert {row.feed for row in tracking} == {"posts", "comments"}
            by_id = {record.id: record for record in records}
            assert {record.entity for record in records} == {"facebook_groups", "reddit_subreddits"}
            for record in records:
                if record.parent_id is not None:
                    assert by_id[record.parent_id].source_identity == record.source_parent_identity
                    assert by_id[record.parent_id].entity == record.entity
        users = UserService(database, setup.paths.config_dir)
        users.add("reviewer", "fixture-reviewer-password")
        users.grant("reviewer", "reddit_subreddits")
        principal = users.authenticate("reviewer", "fixture-reviewer-password")
        assert principal is not None
        monkeypatch.setattr(ObservationTools, "principal", staticmethod(lambda: principal))
        tools = ObservationTools(setup, database, no_auth=False)
        events = tools.events(
            EventQuery(
                page_size=500,
                tail="all",
                severity="debug",
                operations=[
                    "rate_limit.wait",
                    "collection.incomplete",
                    "collection.coverage.staged",
                ],
            )
        )
        cooldowns = [event for event in events.events if event["operation"] == "rate_limit.wait"]
        assert len(cooldowns) == 2
        assert all(event["category"] == "rate_limit" for event in cooldowns)
        assert "facebook" not in events.model_dump_json()
        assert "Older comment" not in events.model_dump_json()
        failures = [
            event for event in events.events if event["operation"] == "collection.incomplete"
        ]
        assert len(failures) == 1
        details = failures[0]["details"]
        assert (
            isinstance(details, dict)
            and details["pass"] == "comments"
            and details["commit_outcome"] == "not_published"
        )
        staged = [
            event for event in events.events if event["operation"] == "collection.coverage.staged"
        ]
        assert len(staged) == 4
        for event in staged:
            details = event["details"]
            assert isinstance(details, dict) and details["commit_outcome"] == "staged"
            assert "previous_checkpoint" in details and "proposed_checkpoint" in details
        summaries = tools.status(StatusPageQuery()).runs
        assert len(summaries) == 3 and all(summary["attempt_count"] == 2 for summary in summaries)
        outcomes: set[str] = set()
        for summary in summaries:
            attempts = summary["attempts"]
            assert isinstance(attempts, list)
            for attempt in attempts:
                assert isinstance(attempt, dict)
                outcomes.add(str(attempt["outcome"]))
        assert outcomes == {"failed", "succeeded"}
        permitted = tools.records(RecordQuery(mode="new_in_context"))
        assert permitted.total_matches == 8 and all(
            item.record.entity == "reddit_subreddits" for item in permitted.records
        )
        with pytest.raises(ToolError, match="Entity access denied"):
            tools.records(RecordQuery(entities=["facebook_groups"]))
    finally:
        database.close()
