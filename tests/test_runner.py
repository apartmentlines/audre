"""Verify orchestration, independent publication, safe replay and ownership with real storage."""

from __future__ import annotations

from audre.config.paths import Setup

from typing import override

import json
import socket
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, get_ident
from uuid import uuid4

import pytest
from playwright.sync_api import Error as BrowserError
from sqlalchemy import func, select
from sqlalchemy.pool import QueuePool

from audre.browser.pacing import PacingPolicy
from audre.browser.errors import BrowserTransportError
from audre.browser.failures import BrowserFailureCapture
from audre.browser.session import BrowserSession, BrowserWorker
from audre.config.credentials import Credentials
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.config.settings import BrowserSettings
from audre.diagnostics.events import EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import CollectedRecord, Entity, JsonObject, Outcome, Profile
from audre.domain.targets import TargetMetadata
from audre.domain.retrieval import (
    ActivityCompletion,
    CollectionCompletion,
    CollectionScope,
    FacebookRetrievalSettings,
    FeedCompletion,
    FeedObservation,
    FeedTracking,
    RedditRetrievalSettings,
    TargetCollection,
)
from audre.domain.errors import (
    AudreError,
    AuthenticationRequired,
    ConfigurationError,
    ErrorCategory,
)
from audre.domain.interfaces import BrowserOperations, IdentityResolution, Site, StepContext
from audre.sites.collection import RecordNormalizer
from audre.domain.registry import Registry
from audre.plans.runner import RunService
from audre.plans.steps import CollectSiteStep, RegisteredStep, StepLibrary
from audre.sites.facebook_data import FacebookTarget
from audre.sites.reddit_data import RedditTarget
from audre.storage.database import Database
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.publication import PublicationContext, Publisher
from audre.storage.tables import (
    Base,
    AttemptRow,
    EventRow,
    PublicationRow,
    RecordRow,
    RunRow,
    TargetResolutionRow,
)


class MemoryBrowser(BrowserSession):
    """Exercise worker and profile ownership without invoking an external browser for control tests."""

    recovered: bool = False

    @override
    def launch(self) -> None:
        """Keep the acquired session lease without starting a browser."""

    @override
    def manual_login(self, url: str) -> None:
        self.worker.check_owner()
        self.recovered = True


class MemoryWorker(BrowserWorker):
    """Use real leases with a deterministic browser boundary in runner control-flow tests."""

    @override
    def session(
        self,
        directory: Path,
        pacing: PacingPolicy | None = None,
        *,
        headless: bool = True,
        settings: BrowserSettings | None = None,
    ) -> BrowserSession:
        self.check_owner()
        browser = MemoryBrowser(
            self, directory, pacing or PacingPolicy(), headless=headless, settings=settings
        )
        self._sessions.append(browser)
        return browser


class ControlledSite:
    """Return schema-valid observations or fail at a selected collection boundary."""

    def __init__(self, name: str) -> None:
        self.name: str = name
        self.collection_settings: (
            type[FacebookRetrievalSettings] | type[RedditRetrievalSettings]
        ) = (FacebookRetrievalSettings if name == "facebook" else RedditRetrievalSettings)
        self.login_url: str = f"https://{name}.example/login"
        self.mode: str = "success"
        self.calls: int = 0
        self.credentials_attempted: int = 0
        self.threads: list[int] = []
        self.windows: list[FeedTracking] = []
        self.boundaries: list[datetime] = []
        self.budgets: list[int] = []
        self.temporaries: list[Path] = []
        self.records: list[CollectedRecord] = []
        self.barrier: Barrier | None = None
        self.owner: int = get_ident()
        self.posted: datetime = datetime.now(UTC) - timedelta(days=1)

    def canonical_target(self, target: str) -> str:
        return FacebookTarget(target).url if self.name == "facebook" else RedditTarget(target).url

    def validate_entity(self, entity: Entity, identities: IdentityResolution) -> None:
        """Apply the same source contract as the built-in discussion adapters."""
        RecordNormalizer(entity, identities).validate_entity()

    def open_login(self, browser: BrowserOperations) -> None:
        browser.navigate(self.login_url)

    def authenticated(self, browser: BrowserOperations) -> bool:
        return self.mode != "auth" or isinstance(browser, MemoryBrowser) and browser.recovered

    def login(self, browser: BrowserOperations, credentials: Mapping[str, str]) -> bool:
        del browser, credentials
        self.credentials_attempted += 1
        return False

    def collect(
        self, target: str, entity: Entity, settings: JsonObject, context: StepContext
    ) -> TargetCollection:
        context.check()
        self.calls += 1
        self.threads.append(get_ident())
        self.temporaries.append(context.temporary_directory)
        assert context.temporary_directory.is_dir()
        resolved = self.canonical_target(target)
        scope = CollectionScope(
            entity=entity.name,
            site="facebook" if self.name == "facebook" else "reddit",
            target=resolved,
        )
        options = self.collection_settings.model_validate(settings)
        self.windows.append(
            context.tracking.get((entity.name, self.name, resolved), {}).get(
                "posts", FeedTracking()
            )
        )
        self.boundaries.append(context.collection_attempt.run_start)
        self.budgets.append(
            id(context.collection_attempt.target(scope, options.collection_timeout_seconds))
        )
        if self.barrier:
            self.barrier.wait(timeout=10)
        if self.mode == "transient" and self.calls == 1 or self.mode == "exhaust":
            raise AudreError("Controlled service unavailable", ErrorCategory.TRANSIENT, 0.001)
        if self.mode == "read_exhausted":
            raise AudreError("Read retry allowance exhausted", ErrorCategory.EXHAUSTED)
        if self.mode in {"transport", "driver"} and self.calls == 1:
            raise (
                BrowserTransportError("body_evicted")
                if self.mode == "transport"
                else BrowserError("NS_ERROR_NET_RESET https://private/?secret=value")
            )
        if self.mode == "hard":
            raise ValueError("private source value must not reach diagnostics")
        if self.mode == "cancel":
            context.cancellation.set()
            context.check()
        if self.mode == "auth" and not self.authenticated(context.browsers[self.name]):
            raise AuthenticationRequired("Controlled login required")
        payload: JsonObject = {
            "id": "one",
            "node_type": "post",
            "kind": "post",
            "content": "Controlled post",
        }
        record = CollectedRecord(
            entity=entity.name,
            source_identity=context.identities.resolve(entity, payload, resolved),
            target=resolved,
            source_url=f"{resolved}/post/one",
            source_posted_at=self.posted,
            retrieved_at=datetime.now(UTC),
            schema_version=entity.schema_version,
            payload=payload,
        )
        self.records = [record]
        if self.mode == "invalid_parent":
            self.records.append(
                record.model_copy(
                    update={"source_identity": '["bad"]', "source_parent_identity": "missing"}
                )
            )
        cutoff = context.collection_attempt.run_start - timedelta(
            days=options.historical_backstop_days
        )
        second = (
            ActivityCompletion(
                requested_posts=options.recent_activity_posts,
                cutoff=cutoff,
                reason="feed_exhausted",
                source_identities=[record.source_identity],
            )
            if isinstance(options, FacebookRetrievalSettings)
            else FeedCompletion(pass_name="comments", cutoff=cutoff, reason="feed_exhausted")
        )
        return TargetCollection(
            records=self.records,
            completion=CollectionCompletion(
                scope=scope,
                requested_target=target,
                source_target_id=resolved.rstrip("/").rsplit("/", 1)[-1],
                run_start=context.collection_attempt.run_start,
                metadata=TargetMetadata(
                    target=resolved,
                    observed_at=context.collection_attempt.run_start,
                    name="Fixture",
                    description="",
                    source_created_at=None,
                    member_count=10,
                ),
                passes=[
                    FeedCompletion(
                        pass_name="posts",
                        cutoff=cutoff,
                        reason="feed_exhausted",
                        observations=[
                            FeedObservation(
                                source_identity=record.source_identity, created_at=self.posted
                            )
                        ],
                    ),
                    second,
                ],
            ),
        )


class RunnerFixture:
    """Use initialized starter TOML, the actual executor and a migrated SQLite database."""

    def __init__(self) -> None:
        Initializer().initialize()
        self.setup: Setup = PathResolver().resolve()
        self.setup.settings.execution.initial_backoff_seconds = 0.001
        self.setup.settings.execution.jitter_fraction = 0
        self.database: Database = Database(self.setup.paths.database_url(self.setup.settings))
        self.writer: EventWriter = EventWriter(self.database, SecretRedactor())
        self.sites: dict[str, ControlledSite] = {
            name: ControlledSite(name) for name in ("facebook", "reddit")
        }
        self.registry: Registry[Site] = Registry[Site]("site")
        for name, site in self.sites.items():
            self.registry.register(name, site)
            path = self.setup.paths.config_dir / "plans" / f"collect_{name}.toml"
            path.write_text(
                path.read_text().replace(
                    "targets = []",
                    (
                        'targets = ["https://www.facebook.com/groups/123/"]'
                        if name == "facebook"
                        else 'targets = ["https://www.reddit.com/r/GROUP/"]'
                    ),
                )
            )
        self.library: StepLibrary = StepLibrary.builtins(self.registry)
        self.service: RunService = RunService(
            self.setup,
            Credentials({}),
            self.writer,
            self.registry,
            self.library,
            worker_factory=MemoryWorker,
        )
        self.set_profile()

    def set_profile(self, plans: list[str] | None = None, *, parallel: bool = False) -> None:
        profile = Profile(
            name="default",
            plans=plans if plans is not None else ["collect_facebook", "collect_reddit"],
            execution_mode="parallel" if parallel else "sequential",
            pacing="fast",
        )
        (self.setup.paths.config_dir / "profiles" / "default.toml").write_text(
            "\n".join(f"{key} = {json.dumps(value)}" for key, value in profile.model_dump().items())
        )

    def count(
        self,
        table: type[Base],
    ) -> int:
        with self.database.read() as session:
            return session.scalar(select(func.count()).select_from(table)) or 0

    def events(self) -> list[EventRow]:
        with self.database.read() as session:
            return list(session.scalars(select(EventRow).order_by(EventRow.id)))


@pytest.fixture
def runner() -> Iterator[RunnerFixture]:
    fixture = RunnerFixture()
    yield fixture
    fixture.database.close()


def test_sequential_publication_tracking_aliases_and_fresh_replays(runner: RunnerFixture) -> None:
    first = runner.service.run("default")
    assert first.run.outcome == Outcome.SUCCEEDED
    assert [item.attempt.plan for item in first.attempts] == ["collect_facebook", "collect_reddit"]
    assert [
        target.publication.inserted
        for item in first.attempts
        for target in item.targets
        if target.publication
    ] == [1, 1]
    second = runner.service.run("default")
    assert first.run.id != second.run.id
    assert [
        target.publication.unchanged
        for item in second.attempts
        for target in item.targets
        if target.publication
    ] == [1, 1]
    assert runner.count(RecordRow) == 2 and runner.count(TargetResolutionRow) == 2
    for site in runner.sites.values():
        assert (
            site.windows[0].newest_timestamp is None
            and site.windows[1].newest_timestamp == site.posted
        )
        assert site.windows[1].last_completed_run == site.boundaries[0]
        assert len(set(site.temporaries)) == 2 and all(
            not path.exists() for path in site.temporaries
        )
        assert site.threads == [site.owner, site.owner]


def test_parallel_plans_have_distinct_worker_owners_and_independent_commits(
    runner: RunnerFixture,
) -> None:
    runner.set_profile(parallel=True)
    barrier = Barrier(2)
    for site in runner.sites.values():
        site.barrier = barrier
    result = runner.service.run("default")
    assert result.run.outcome == Outcome.SUCCEEDED, result
    assert runner.count(RecordRow) == 2
    assert len({site.threads[0] for site in runner.sites.values()}) == 2
    assert all(site.threads[0] != site.owner for site in runner.sites.values())


@pytest.mark.parametrize(
    "mode,category",
    [
        ("hard", ErrorCategory.HARD),
        ("invalid_parent", ErrorCategory.HARD),
        ("exhaust", ErrorCategory.EXHAUSTED),
        ("read_exhausted", ErrorCategory.EXHAUSTED),
    ],
)
def test_failed_target_discards_its_work_and_continues_unrelated_plan(
    runner: RunnerFixture, mode: str, category: ErrorCategory
) -> None:
    runner.sites["facebook"].mode = mode
    result = runner.service.run("default")
    assert [item.attempt.outcome for item in result.attempts] == [Outcome.FAILED, Outcome.SUCCEEDED]
    assert result.attempts[0].category == category
    if mode != "exhaust":
        assert runner.sites["facebook"].calls == 1
        assert not any(event.operation == "retry.scheduled" for event in runner.events())
    assert (
        runner.count(RecordRow)
        == runner.count(PublicationRow)
        == runner.count(TargetResolutionRow)
        == 1
    )
    assert all(not path.exists() for site in runner.sites.values() for path in site.temporaries)
    assert "private source value" not in str(
        [(event.message, event.details) for event in runner.events()]
    )
    assert any(
        event.details.get("traceback")
        for event in runner.events()
        if event.operation == "attempt.stopped"
    )


@pytest.mark.parametrize("mode,error_type", [("hard", "ValueError"), ("transient", "AudreError")])
def test_collection_failure_captures_browser_evidence_before_recovery(
    runner: RunnerFixture,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    error_type: str,
) -> None:
    """Enable passive capture for normal runs and snapshot both parser and retryable failures."""
    captured: list[tuple[str, str, str]] = []

    def failure(capture: BrowserFailureCapture, operation: str, kind: str) -> None:
        assert capture.redactor is runner.writer.redactor
        captured.append((capture.site, operation, kind))

    monkeypatch.setattr(BrowserFailureCapture, "failure", failure)
    runner.set_profile(["collect_facebook"])
    runner.sites["facebook"].mode = mode
    result = runner.service.run("default")
    assert captured == [("facebook", "collection", error_type)]
    assert result.run.outcome == (Outcome.FAILED if mode == "hard" else Outcome.SUCCEEDED)


@pytest.mark.parametrize("mode", ["transient", "transport", "driver"])
def test_safe_retry_discards_temporary_state_and_records_required_wait(
    runner: RunnerFixture, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    relaunched: list[bool] = []

    def relaunch(browser: MemoryBrowser, *, headless: bool) -> None:
        browser.worker.check_owner()
        relaunched.append(headless)

    monkeypatch.setattr(MemoryBrowser, "relaunch", relaunch)
    runner.sites["facebook"].mode = mode
    result = runner.service.run("default")
    assert result.run.outcome == Outcome.SUCCEEDED
    site = runner.sites["facebook"]
    assert site.calls == 2 and len(set(site.temporaries)) == 2
    assert len(set(site.boundaries)) == len(set(site.budgets)) == 1
    assert site.windows[0] == site.windows[1]
    retry = next(event for event in runner.events() if event.operation == "retry.scheduled")
    assert retry.retry_number == 1 and retry.next_retry_at is not None
    assert (retry.next_retry_at - retry.occurred_at).total_seconds() > 0
    assert len(relaunched) == (0 if mode == "transient" else 1)
    assert "secret" not in retry.message and "private" not in retry.message
    assert runner.count(PublicationRow) == 2


def test_unsafe_operations_are_not_replayed(runner: RunnerFixture) -> None:
    operation = CollectSiteStep(runner.sites["facebook"])
    runner.library.steps.register(
        "unsafe", RegisteredStep(operation, settings_type=FacebookRetrievalSettings)
    )
    path = runner.setup.paths.config_dir / "plans" / "collect_facebook.toml"
    path.write_text(
        path.read_text().replace('implementation = "facebook_collect"', 'implementation = "unsafe"')
    )
    runner.sites["facebook"].mode = "transient"
    result = runner.service.run("default")
    assert result.attempts[0].category == ErrorCategory.TRANSIENT
    assert runner.sites["facebook"].calls == 1


@pytest.mark.parametrize("interactive", [False, True])
def test_auth_warning_is_retained_and_recovery_requires_verified_session(
    runner: RunnerFixture, interactive: bool
) -> None:
    runner.sites["facebook"].mode = "auth"
    runner.service.credentials = Credentials(
        {"AUDRE_FACEBOOK_USERNAME": "fixture", "AUDRE_FACEBOOK_PASSWORD": "fixture"}
    )
    result = runner.service.run("default", interactive=interactive)
    assert result.attempts[0].attempt.outcome == (
        Outcome.SUCCEEDED if interactive else Outcome.DEFERRED
    )
    assert result.attempts[1].attempt.outcome == Outcome.SUCCEEDED
    assert runner.sites["facebook"].credentials_attempted == 1
    warnings = [
        event for event in runner.events() if event.category == ErrorCategory.AUTHENTICATION
    ]
    assert warnings and all(event.severity == "warning" for event in warnings)
    assert runner.count(RecordRow) == (2 if interactive else 1)


def test_cancellation_discards_results_and_stops_pending_plans(runner: RunnerFixture) -> None:
    runner.sites["facebook"].mode = "cancel"
    result = runner.service.run("default")
    assert result.run.outcome == Outcome.CANCELLED
    assert all(item.attempt.outcome == Outcome.CANCELLED for item in result.attempts)
    assert runner.sites["reddit"].calls == 0 and runner.count(PublicationRow) == 0


def test_selected_validation_and_profile_ownership_precede_all_work(runner: RunnerFixture) -> None:
    path = runner.setup.paths.config_dir / "plans" / "collect_reddit.toml"
    path.write_text(
        path.read_text().replace('targets = ["https://www.reddit.com/r/GROUP/"]', "targets = []")
    )
    with pytest.raises(ConfigurationError, match="target"):
        runner.service.run("default")
    assert all(site.calls == 0 for site in runner.sites.values())
    runner.set_profile(["collect_facebook"])
    assert runner.service.validate("default").profile.plans == ["collect_facebook"]
    profile_path = runner.setup.paths.config_dir / "profiles" / "default.toml"
    with Ownership(runner.database).profile(profile_path):
        with pytest.raises(OwnershipUnavailable, match="profile already running"):
            runner.service.run("default")
    (path.parent / "overlap.toml").write_text(
        (path.parent / "collect_facebook.toml")
        .read_text()
        .replace('name = "collect_facebook"', 'name = "overlap"')
    )
    runner.set_profile(["collect_facebook", "overlap"], parallel=True)
    with pytest.raises(ConfigurationError, match="disjoint"):
        runner.service.run("default")


def test_restart_reconciles_committed_and_interrupted_attempts_without_resume(
    runner: RunnerFixture,
) -> None:
    completed = runner.service.run("default")
    audit = runner.service.audit
    path = runner.setup.paths.config_dir / "profiles" / "default.toml"
    crashed = audit.start_run(
        "default",
        str(path.resolve()),
        99999999,
        socket.gethostname(),
        str(uuid4()),
        datetime.now(UTC),
    )
    committed = audit.start_attempt(
        crashed, "collect_facebook", ["facebook_groups"], datetime.now(UTC)
    )
    interrupted = audit.start_attempt(
        crashed, "collect_reddit", ["reddit_subreddits"], datetime.now(UTC)
    )
    prepared = runner.service.validate("default")
    Publisher(runner.database).publish(
        runner.sites["facebook"].records,
        prepared.entities,
        PublicationContext(
            run_id=crashed.id, attempt_id=committed.id, profile="default", plan=committed.plan
        ),
        datetime.now(UTC),
    )
    current = runner.service.run("default")
    assert current.run.outcome == Outcome.SUCCEEDED and completed.run.id != current.run.id
    with runner.database.read() as session:
        committed_row = session.get(AttemptRow, str(committed.id.value))
        interrupted_row = session.get(AttemptRow, str(interrupted.id.value))
        crashed_row = session.get(RunRow, str(crashed.id.value))
        assert committed_row is not None and committed_row.outcome == Outcome.SUCCEEDED
        assert interrupted_row is not None and interrupted_row.outcome == Outcome.INTERRUPTED
        assert crashed_row is not None and crashed_row.outcome == Outcome.INTERRUPTED
    assert all(site.calls == 2 for site in runner.sites.values())


def test_server_wait_budget_refuses_early_retry(runner: RunnerFixture) -> None:
    runner.setup.settings.execution.max_retry_wait_seconds = 0.0001
    runner.sites["facebook"].mode = "transient"
    result = runner.service.run("default")
    assert result.attempts[0].category == ErrorCategory.EXHAUSTED
    assert runner.sites["facebook"].calls == 1
    assert result.attempts[1].attempt.outcome == Outcome.SUCCEEDED


def test_unverified_interactive_login_defers_without_false_success(
    runner: RunnerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.sites["facebook"].mode = "auth"

    def unverified_login(browser: MemoryBrowser, url: str) -> None:
        """Leave authentication unverified after the simulated login."""
        del browser, url
        return None

    monkeypatch.setattr(MemoryBrowser, "manual_login", unverified_login)
    result = runner.service.run("default", interactive=True)
    assert result.run.outcome == Outcome.DEFERRED
    assert result.attempts[0].attempt.outcome == Outcome.DEFERRED
    assert runner.count(RecordRow) == 1


def test_browser_cleanup_failure_retains_committed_targets(runner: RunnerFixture) -> None:
    class FailedCleanup(MemoryWorker):
        """Represent failure closing the shared browser after target publication."""

        @override
        def __exit__(self, *args: object) -> None:
            super().__exit__(*args)
            raise OSError("Controlled browser cleanup failure")

    runner.set_profile(["collect_facebook"])
    runner.service.worker_factory = FailedCleanup
    result = runner.service.run("default")
    assert runner.sites["facebook"].records
    assert result.run.outcome == Outcome.FAILED
    assert runner.count(PublicationRow) == 1
    assert result.attempts[0].targets[0].publication is not None


def test_no_tracking_transaction_survives_into_collection(
    runner: RunnerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = ControlledSite.collect

    def checked(
        site: ControlledSite,
        target: str,
        entity: Entity,
        settings: JsonObject,
        context: StepContext,
    ) -> TargetCollection:
        pool = runner.database.engine.pool
        assert isinstance(pool, QueuePool) and pool.checkedout() == 0
        return original(site, target, entity, settings, context)

    monkeypatch.setattr(ControlledSite, "collect", checked)
    assert runner.service.run("default").run.outcome == Outcome.SUCCEEDED
