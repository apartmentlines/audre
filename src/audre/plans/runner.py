"""Execute independently owned plan attempts and publish only complete successful collections."""

from __future__ import annotations

from audre.domain.contracts import Plan

from audre.storage.database import Database

from collections.abc import Generator

import os
import socket
import traceback
from time import monotonic
from contextlib import ExitStack, contextmanager
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Event as Cancellation, Lock
from uuid import uuid4
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError
from audre.browser.errors import BrowserFailures, BrowserTransportError
from pydantic import Field, JsonValue, computed_field
from sqlalchemy.exc import SQLAlchemyError

from audre.browser.login import LoginAssistance
from audre.browser.pacing import PacingPolicy
from audre.browser.evidence import BrowserActionTrace
from audre.browser.failures import BrowserFailureCapture
from audre.browser.service import LoginService
from audre.browser.session import BrowserSession, BrowserWorker
from audre.browser.rate_limits import SiteCooldown
from audre.browser.traffic import BrowserTraffic
from audre.config.credentials import Credentials, SITE_CREDENTIALS
from audre.config.entities import EntityLoader, IdentityResolver
from audre.config.loader import ConfigurationLoader
from audre.config.paths import Setup
from audre.config.runtime import RunOverrides
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.context import EventContext
from audre.diagnostics.logging import EventLogging
from audre.diagnostics.browser import BrowserDiagnostics
from audre.diagnostics.runtime import RuntimeMetadata
from audre.domain.contracts import (
    Contract,
    Entity,
    Event,
    JsonObject,
    Outcome,
    PlanAttempt,
    ProfileRun,
)
from audre.domain.errors import (
    AuthenticationRequired,
    AudreError,
    ConfigurationError,
    ErrorCategory,
)
from audre.domain.interfaces import Site
from audre.domain.registry import Registry
from audre.domain.retrieval import FeedTracking
from audre.models.service import ModelService
from audre.plans.context import ExecutionContext
from audre.plans.pipeline import Pipeline, PreparedPlan
from audre.plans.preflight import Preflight, PreparedProfile, TrackingReader
from audre.plans.recovery import CrashRecovery
from audre.plans.retry import RetryPolicy
from audre.plans.steps import CollectedRecords, CollectSiteStep, StepLibrary
from audre.plans.temporary import TemporaryWorkspace
from audre.sites.registry import Sites
from audre.storage.locks import Ownership
from audre.storage.publication import PublicationContext, PublicationResult, Publisher
from audre.storage.history import CollectionHistory
from audre.sites.traversal import CollectionAttempt
from audre.search.worker import SearchWorker


class AttemptResult(Contract):
    """Return one independently recorded terminal outcome without collected payloads."""

    attempt: PlanAttempt
    publication: PublicationResult | None = None
    targets: list[AttemptResult] = Field(default_factory=list)
    stop_plan: bool = Field(default=False, exclude=True)
    category: ErrorCategory | None = None
    message: str

    @computed_field
    @property
    def publication_counts(self) -> dict[str, int]:
        """Report committed work even when another target makes the plan fail."""
        publications = [item.publication for item in self.targets if item.publication]
        if self.publication is not None:
            publications.append(self.publication)
        return {"publications": len(publications)} | {
            name: sum(getattr(item, name) for item in publications)
            for name in ("inserted", "updated", "unchanged", "skipped")
        }


class RunResult(Contract):
    """Summarize a profile while retaining every plan's distinct warning/failure outcome."""

    run: ProfileRun
    attempts: list[AttemptResult] = Field(default_factory=list)


@dataclass
class RunControl:
    """Share cancellation, indexing notifications and serialized human assistance."""

    cancellation: Cancellation
    interactive: bool = False
    notify: Callable[[str], None] | None = None
    assistance: Lock = field(default_factory=Lock)
    search: SearchWorker | None = None


class RunService:
    """Compose library services without exposing transactions or publication to steps."""

    def __init__(
        self,
        setup: Setup,
        credentials: Credentials,
        writer: EventWriter,
        sites: Registry[Site] | None = None,
        library: StepLibrary | None = None,
        models: ModelService | None = None,
        identities: IdentityResolver | None = None,
        *,
        worker_factory: Callable[[], BrowserWorker] = BrowserWorker,
    ) -> None:
        self.setup: Setup = setup
        self.credentials: Credentials = credentials
        self.writer: EventWriter = writer
        self.database: Database = writer.database
        self.sites: Registry[Site] = sites or Sites.builtins()
        self.library: StepLibrary = library or StepLibrary.builtins(self.sites)
        self.models: ModelService = models or ModelService(
            credentials, settings=setup.settings.models
        )
        self.identities: IdentityResolver = identities or IdentityResolver()
        self.pipeline: Pipeline = Pipeline(self.library)
        self.configuration: ConfigurationLoader = ConfigurationLoader(setup.paths.config_dir)
        self.preflight: Preflight = Preflight(
            self.configuration,
            EntityLoader(setup.paths.config_dir),
            self.identities,
            self.sites,
            self.pipeline,
            self.models,
            self.database,
        )
        self.audit: AuditLifecycle = AuditLifecycle(writer)
        self.worker_factory: Callable[[], BrowserWorker] = worker_factory
        from audre.search.service import SearchService

        self.search: SearchService = SearchService(setup, self.database, credentials)

    def validate(self, profile: str, overrides: RunOverrides | None = None) -> PreparedProfile:
        """Validate only selected operations without browsers or collection writes."""
        return self.preflight.prepare(profile, overrides or RunOverrides())

    def run(
        self,
        profile: str,
        overrides: RunOverrides | None = None,
        *,
        interactive: bool = False,
        cancellation: Cancellation | None = None,
        notify: Callable[[str], None] | None = None,
        on_started: Callable[[ProfileRun], None] | None = None,
    ) -> RunResult:
        """Decline profile overlap immediately and keep every plan's commit independent."""
        path = self.configuration.path("profiles", profile).resolve()
        with Ownership(self.database).collection(), Ownership(self.database).profile(path):
            prepared = self.validate(profile, overrides)
            CrashRecovery(self.writer).reconcile(str(path), socket.gethostname(), datetime.now(UTC))
            TemporaryWorkspace.cleanup_abandoned(self.setup.paths.cache_dir)
            with Ownership(self.database).publication(sorted(prepared.entities)):
                run = self.audit.start_run(
                    profile,
                    str(path),
                    os.getpid(),
                    socket.gethostname(),
                    str(uuid4()),
                    datetime.now(UTC),
                )
            control = RunControl(cancellation or Cancellation(), interactive, notify)
            started = monotonic()
            if on_started is not None:
                on_started(run)
            metadata = RuntimeMetadata.snapshot(self.setup)
            metadata["profile"] = prepared.profile.model_dump(mode="json")
            self.writer.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="debug",
                    operation="run.configuration",
                    message="Execution versions and settings",
                    run_id=run.id,
                    profile=profile,
                    details=metadata,
                )
            )
            search_events = self.writer.bind(
                EventContext(run_id=run.id, profile=profile, entities=tuple(prepared.entities))
            )
            with SearchWorker(self.search.writer, control.cancellation, search_events) as search:
                control.search = search
                results = self.dispatch(prepared, run, control)
            run.outcome = self.outcome(results)
            run.finished_at = datetime.now(UTC)
            self.audit.transition(
                Event(
                    occurred_at=run.finished_at,
                    severity="error" if run.outcome == Outcome.FAILED else "info",
                    operation="run.completed",
                    message="Profile run completed",
                    run_id=run.id,
                    profile=profile,
                    outcome=run.outcome,
                    details={"plans": len(results), "duration_seconds": monotonic() - started},
                )
            )
            return RunResult(run=run, attempts=results)

    def dispatch(
        self, prepared: PreparedProfile, run: ProfileRun, control: RunControl
    ) -> list[AttemptResult]:
        """Create browser and ORM owners inside each worker; joins never transfer their handles."""

        def execute(plan: PreparedPlan) -> AttemptResult:
            executor = AttemptExecutor(self, prepared, plan, run, control)
            context = EventContext(
                run_id=run.id,
                attempt_id=executor.attempt.id,
                profile=run.profile,
                plan=plan.plan.name,
                entities=tuple(plan.plan.entities),
            )
            with EventLogging.bind(self.writer.bind(context)):
                return executor.run()

        if prepared.profile.execution_mode == "sequential":
            return [execute(plan) for plan in prepared.plans]
        with ThreadPoolExecutor(
            max_workers=self.setup.settings.execution.max_workers, thread_name_prefix="audre-plan"
        ) as pool:
            futures = [pool.submit(execute, plan) for plan in prepared.plans]
            try:
                return [future.result() for future in futures]
            except KeyboardInterrupt:
                control.cancellation.set()
                return [future.result() for future in futures]

    @staticmethod
    def outcome(results: list[AttemptResult]) -> Outcome:
        """Keep failures, cancellation and login deferral distinct in the profile summary."""
        states = {result.attempt.outcome for result in results}
        for outcome in (Outcome.FAILED, Outcome.CANCELLED, Outcome.INTERRUPTED, Outcome.DEFERRED):
            if outcome in states:
                return outcome
        return Outcome.SUCCEEDED


class AttemptExecutor:
    """Own one attempt's browser lifecycle, replay policy and atomic publication boundary."""

    def __init__(
        self,
        service: RunService,
        profile: PreparedProfile,
        plan: PreparedPlan,
        run: ProfileRun,
        control: RunControl,
        parent: PlanAttempt | None = None,
    ) -> None:
        self.service: RunService = service
        self.profile: PreparedProfile = profile
        self.prepared: PreparedPlan = plan
        self.profile_run: ProfileRun = run
        self.control: RunControl = control
        self.plan: Plan = plan.plan
        self.entities: dict[str, Entity] = {
            name: profile.entities[name].model_copy(deep=True) for name in self.plan.entities
        }
        self.attempt: PlanAttempt = service.audit.start_attempt(
            run,
            self.plan.name,
            self.plan.entities,
            datetime.now(UTC),
            parent_attempt_id=parent.id if parent else None,
            target=self.plan.targets[0] if parent else None,
            target_count=len(plan.target_executions),
            outcome=Outcome.PENDING if parent else Outcome.RUNNING,
        )
        self.retry: RetryPolicy = RetryPolicy(service.setup.settings.execution, service.library)
        self.login: LoginAssistance = LoginAssistance()
        self.auth_recoveries: int = 0
        self.collection_attempt: CollectionAttempt = CollectionAttempt(
            parent.started_at if parent else self.attempt.started_at
        )
        self.tracking: dict[tuple[str, str, str], dict[str, FeedTracking]] = {}

    def transition(
        self,
        outcome: Outcome,
        operation: str,
        message: str,
        *,
        category: ErrorCategory | None = None,
        details: JsonObject | None = None,
        retry_number: int | None = None,
        next_retry_at: datetime | None = None,
        site: str | None = None,
    ) -> None:
        """Commit audit history independently, before any subsequent browsing or waiting."""
        now = datetime.now(UTC)
        severity = (
            "warning"
            if category == ErrorCategory.AUTHENTICATION or outcome == Outcome.RETRYING
            else "error" if outcome == Outcome.FAILED else "info"
        )
        self.service.audit.transition(
            Event(
                occurred_at=now,
                run_id=self.profile_run.id,
                attempt_id=self.attempt.id,
                profile=self.profile_run.profile,
                plan=self.plan.name,
                entities=self.plan.entities,
                site=site,
                severity=severity,
                category=category,
                operation=operation,
                message=message,
                outcome=outcome,
                details=details or {},
                retry_number=retry_number,
                next_retry_at=next_retry_at,
            )
        )
        self.attempt.outcome = outcome
        self.attempt.finished_at = now if outcome.terminal else None

    def run(self, browsers: dict[str, BrowserSession] | None = None) -> AttemptResult:
        """Execute a complete target pipeline and commit only validated final output."""
        if self.prepared.target_executions:
            return self.run_targets()
        try:
            self.check()
            if self.attempt.outcome == Outcome.PENDING:
                self.transition(Outcome.RUNNING, "target.started", "Target execution started")
            self.tracking = TrackingReader(self.service.database).read(self.prepared)
            if browsers is None:
                with self.service.worker_factory() as worker:
                    collection = self.collect(self.browsers(worker))
            else:
                collection = self.collect(browsers)
            self.check()
            if collection is None:
                self.transition(
                    Outcome.DEFERRED,
                    "attempt.deferred",
                    "Login remains unverified; temporary collection discarded",
                    category=ErrorCategory.AUTHENTICATION,
                )
                return AttemptResult(
                    attempt=self.attempt,
                    category=ErrorCategory.AUTHENTICATION,
                    message="Login required",
                )
            self.validate_collection(collection)
            self.service.writer.bind(
                EventContext(
                    run_id=self.profile_run.id,
                    attempt_id=self.attempt.id,
                    profile=self.profile_run.profile,
                    plan=self.plan.name,
                    entities=tuple(self.plan.entities),
                )
            ).emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="debug",
                    operation="publication.validation",
                    message="Execution collection and checkpoint evidence validated",
                    details={
                        "records": len(collection.records),
                        "targets": len(collection.targets),
                        "checkpoints": len(collection.collections),
                    },
                )
            )
            publication = Publisher(self.service.database, self.service.identities).publish(
                collection.records,
                self.entities,
                PublicationContext(
                    run_id=self.profile_run.id,
                    attempt_id=self.attempt.id,
                    profile=self.profile_run.profile,
                    plan=self.plan.name,
                    parent_attempt_id=self.attempt.parent_attempt_id,
                    target=self.attempt.target,
                ),
                datetime.now(UTC),
                cancellation=self.control.cancellation,
                targets=collection.targets,
                collections=collection.collections,
            )
        except (Exception, KeyboardInterrupt) as exc:
            return self.failed(exc)
        finally:
            self.collection_attempt.begin_replay()
        self.transition(
            Outcome.SUCCEEDED,
            "attempt.completed",
            "Execution published successfully",
            details={
                "publication_id": publication.publication_id,
                "inserted": publication.inserted,
                "updated": publication.updated,
                "unchanged": publication.unchanged,
                "skipped": publication.skipped,
            },
        )
        if not self.control.cancellation.is_set() and self.control.search is not None:
            self.control.search.notify()
        return AttemptResult(
            attempt=self.attempt, publication=publication, message="Execution completed"
        )

    def collect(self, browsers: dict[str, BrowserSession]) -> CollectedRecords | None:
        """Capture diagnostics for this execution while retaining the owning browser session."""
        try:
            return self.execute(browsers)
        finally:
            BrowserDiagnostics(self.service.setup, self.service.writer).finish(
                browsers, self.service.sites, self.profile_run, self.attempt
            )

    def run_targets(self) -> AttemptResult:
        """Commit targets in order, retaining successful work across independent failures."""
        children: list[AttemptExecutor] = []
        results: list[AttemptResult] = []
        try:
            for prepared in self.prepared.target_executions:
                children.append(
                    AttemptExecutor(
                        self.service,
                        self.profile,
                        prepared,
                        self.profile_run,
                        self.control,
                        parent=self.attempt,
                    )
                )
            self.check()
            with self.service.worker_factory() as worker:
                browsers = self.browsers(worker)
                for child in children:
                    for site, browser in browsers.items():
                        if browser.traffic is not None:
                            scoped_traffic = child.traffic(site)
                            browser.traffic.pause = scoped_traffic.pause
                            browser.traffic.emit = scoped_traffic.emit
                    context = EventContext(
                        run_id=self.profile_run.id,
                        attempt_id=child.attempt.id,
                        profile=self.profile_run.profile,
                        plan=self.plan.name,
                        entities=tuple(child.plan.entities),
                    )
                    with EventLogging.bind(self.service.writer.bind(context)):
                        result = child.run(browsers)
                    results.append(result)
                    if result.stop_plan:
                        self.check()
                        raise AudreError(
                            "Shared execution infrastructure failed; inspect diagnostics"
                        )
            outcome = self.service.outcome(results)
            first_failure = next(
                (
                    item
                    for item in results
                    if item.attempt.outcome == outcome and item.category is not None
                ),
                None,
            )
            self.transition(
                outcome,
                "attempt.completed",
                "Plan target executions finished",
                category=first_failure.category if first_failure else None,
                details={
                    "targets": len(results),
                    "published_targets": sum(item.publication is not None for item in results),
                },
            )
            return AttemptResult(
                attempt=self.attempt,
                targets=results,
                category=first_failure.category if first_failure else None,
                message="Plan target executions finished",
            )
        except (Exception, KeyboardInterrupt) as exc:
            for child in children[len(results) :]:
                results.append(child.failed(exc))
            result = self.failed(exc)
            result.targets = results
            return result

    def browsers(self, worker: BrowserWorker) -> dict[str, BrowserSession]:
        """Open each declared site on this worker with independent visibility and pacing."""
        browsers: dict[str, BrowserSession] = {}
        for name in sorted(self.plan.sites):
            self.check()
            browser = worker.session(
                LoginService.storage_directory(
                    self.service.setup.paths.state_dir, self.profile.profile.name, name
                ),
                PacingPolicy(self.profile.profile.pacing, cancellation=self.control.cancellation),
                headless=self.profile.profile.headless,
                settings=self.service.setup.settings.browser,
            )
            browser.traffic = self.traffic(name)
            browser.failure_capture = BrowserFailureCapture(self.service.writer.redactor, name)
            if self.service.setup.settings.diagnostics.traces:
                browser.trace = BrowserActionTrace()
            browsers[name] = browser.__enter__()
        return browsers

    def traffic(self, site: str) -> BrowserTraffic:
        """Bind persistent throttling to this attempt's trusted clocks and scoped audit."""

        def emit(operation: str, details: JsonObject) -> None:
            self.transition(
                Outcome.RETRYING if operation == "rate_limit.wait" else Outcome.RUNNING,
                operation,
                (
                    "Site traffic paused for cooldown"
                    if operation == "rate_limit.wait"
                    else "Resuming interrupted source read"
                ),
                category=ErrorCategory.RATE_LIMIT,
                site=site,
                details=details,
                next_retry_at=(
                    datetime.fromisoformat(str(details["next_attempt_at"]))
                    if operation == "rate_limit.wait"
                    else None
                ),
            )

        hostname = urlsplit(self.service.sites.resolve(site).login_url).hostname
        if hostname is None:
            raise ConfigurationError("Site login URL has no hostname")
        return BrowserTraffic(
            SiteCooldown(
                self.service.setup.paths.state_dir,
                site,
                self.service.setup.settings.rate_limits.for_site(site),
                self.control.cancellation,
            ),
            hostname,
            pause=lambda: self.collection_attempt.site_cooldown(site),
            emit=emit,
        )

    def execute(self, browsers: dict[str, BrowserSession]) -> CollectedRecords | None:
        """Replay safe reads with fresh intermediates; return None only for unresolved login."""
        attempts, waited = 1, 0.0
        while True:
            self.check()
            try:
                return self.pipeline(browsers)
            except AuthenticationRequired as exc:
                if not self.authenticate(exc, browsers):
                    return None
            except (AudreError, BrowserError) as exc:
                for browser in browsers.values():
                    browser.capture_failure("collection", type(exc).__name__)
                error = self.normalize(exc)
                EventLogging.event(
                    Event(
                        occurred_at=datetime.now(UTC),
                        severity="debug",
                        operation="retry.checked",
                        message="Checking retry eligibility",
                        category=error.category,
                        details={"attempt_number": attempts, "waited_seconds": waited},
                    )
                )
                delay = self.retry.delay(error, attempts, waited, self.prepared)
                self.transition(
                    Outcome.RETRYING,
                    "retry.scheduled",
                    str(error),
                    category=ErrorCategory.TRANSIENT,
                    retry_number=attempts,
                    next_retry_at=datetime.now(UTC) + timedelta(seconds=delay),
                    details={"delay_seconds": delay},
                )
                if self.control.cancellation.wait(delay):
                    self.check()
                waited += delay
                attempts += 1
                if isinstance(error, BrowserTransportError):
                    for browser in browsers.values():
                        self.check()
                        browser.relaunch(headless=self.profile.profile.headless)
                self.transition(
                    Outcome.RUNNING,
                    "attempt.restarted",
                    "Retrying safe execution from its beginning",
                )
            except Exception as exc:
                for browser in browsers.values():
                    browser.capture_failure("collection", type(exc).__name__)
                raise

    def pipeline(self, browsers: dict[str, BrowserSession]) -> CollectedRecords:
        """Reuse fixed coverage windows and discard temporary outputs before returning values."""
        self.collection_attempt.begin_replay()
        with TemporaryWorkspace(self.service.setup.paths.cache_dir) as temporary:
            context = ExecutionContext(
                run_id=self.profile_run.id,
                attempt_id=self.attempt.id,
                profile=self.profile_run.profile,
                plan=self.plan,
                entities=self.entities,
                identities=self.service.identities,
                browsers=browsers,
                temporary_directory=temporary,
                cancellation=self.control.cancellation,
                model_service=self.service.models,
                diagnostics=self.service.writer,
                tracking=self.tracking,
                history=CollectionHistory(self.service.database),
                collection_attempt=self.collection_attempt,
                configuration={
                    "execution": self.service.setup.settings.execution.model_dump(mode="json")
                },
            )
            result = self.service.pipeline.execute(self.prepared, context)
            if result.final is None or not self.entities:
                return CollectedRecords()
            if not isinstance(result.final, CollectedRecords):
                raise ConfigurationError("Publishing plan did not return collected_records")
            return result.final.model_copy(deep=True)

    def authenticate(
        self, error: AuthenticationRequired, browsers: dict[str, BrowserSession]
    ) -> bool:
        """Try supplied credentials once, serialize private assistance and require verification."""
        if error.site not in browsers:
            raise AudreError(
                "Authentication interruption did not identify an owned site"
            ) from error
        self.transition(
            Outcome.AWAITING_LOGIN,
            "login.required",
            str(error),
            category=ErrorCategory.AUTHENTICATION,
            site=error.site,
        )
        if self.auth_recoveries >= self.service.setup.settings.execution.max_auth_recoveries:
            return False
        self.auth_recoveries += 1
        site = self.service.sites.resolve(error.site)
        credentials = {
            key: value
            for key, variable in zip(("username", "password"), SITE_CREDENTIALS.get(error.site, ()))
            if (value := self.service.credentials.get(variable))
        }
        with self.control.assistance:
            self.check()
            if self.control.interactive and self.control.notify:
                self.control.notify(
                    f"{site.name}: login required. Complete private browser login if it opens, "
                    + "then close its window."
                )
            outcome = self.login.ensure(
                site,
                browsers[error.site],
                credentials,
                interactive=self.control.interactive,
                manual_handoff=self.login_handoff,
            )
        self.check()
        if outcome != Outcome.SUCCEEDED:
            return False
        self.transition(Outcome.RUNNING, "login.recovered", "Saved login verified", site=site.name)
        if not self.retry.safe(self.prepared):
            raise AudreError("Login recovered but this plan contains operations unsafe to replay")
        if not self.profile.profile.headless:
            browsers[error.site].relaunch(headless=False)
        return True

    @contextmanager
    def login_handoff(self) -> Generator[None]:
        """Exclude only explicit manual assistance, not automatic login checks or retry waits."""
        with ExitStack() as handoff:
            for deadline in set(self.collection_attempt.deadlines.values()):
                handoff.enter_context(deadline.interactive_login())
            yield

    def validate_collection(self, collection: CollectedRecords) -> None:
        """Require target provenance and declared entities before entering publication ownership."""
        resolutions = {(target.entity, target.resolved) for target in collection.targets}
        for target in collection.targets:
            if target.entity not in self.entities or target.requested not in self.plan.targets:
                raise ConfigurationError("Collection target resolution exceeds plan scope")
        for record in collection.records:
            if record.entity not in self.entities or (
                record.target not in self.plan.targets
                and (record.entity, record.target) not in resolutions
            ):
                raise ConfigurationError("Collected record exceeds declared plan scope")
        self.validate_receipts(collection)
        self.validate_required_targets()

    def validate_receipts(self, collection: CollectedRecords) -> None:
        """Compare final outputs to detached results retained by trusted collection operations."""
        receipts = self.collection_attempt.receipts
        evidence = {
            (item.scope.entity, item.scope.site, item.scope.target): item
            for item in collection.collections
        }
        if len(evidence) != len(collection.collections) or set(evidence) != set(receipts):
            raise ConfigurationError(
                "Final collection evidence does not match completed source reads"
            )
        for key, receipt in receipts.items():
            if evidence[key] != receipt.completion:
                raise ConfigurationError(
                    "Final collection changed verified source completion evidence"
                )
            expected = {record.source_identity: record for record in receipt.records}
            actual = {
                record.source_identity: record
                for record in collection.records
                if (record.entity, record.target) == (key[0], key[2])
            }
            if actual != expected:
                raise ConfigurationError(
                    "Final collection omitted or changed completed source records"
                )
            completion = receipt.completion
            if not any(
                target.entity == key[0]
                and target.requested == completion.requested_target
                and target.resolved == key[2]
                for target in collection.targets
            ):
                raise ConfigurationError("Completed source read lacks its target resolution")

    def validate_required_targets(self) -> None:
        """Require every configured source target even when a model omits a collection call."""
        required_sites: set[str] = set()
        for step in self.prepared.steps:
            operation = step.registration.implementation
            if isinstance(operation, CollectSiteStep):
                required_sites.add(operation.site.name)
            for name in step.definition.tools:
                tool = self.service.library.tools.resolve(name).implementation
                if isinstance(tool, CollectSiteStep):
                    required_sites.add(tool.site.name)
        for site_name in required_sites:
            site = self.service.sites.resolve(site_name)
            for requested in self.plan.targets:
                try:
                    site.canonical_target(requested)
                except ConfigurationError:
                    continue
                if not any(
                    item.completion.scope.site == site_name
                    and item.completion.requested_target == requested
                    for item in self.collection_attempt.receipts.values()
                ):
                    raise ConfigurationError(
                        "Required collection target has no completed coupled source read"
                    )

    def check(self) -> None:
        """Respect cancellation between owned resources and before publication."""
        if self.control.cancellation.is_set():
            raise AudreError("Profile run cancelled", ErrorCategory.CANCELLATION)

    @staticmethod
    def normalize(error: BaseException) -> AudreError:
        """Classify known timeouts; unexpected exceptions remain safely described hard failures."""
        return BrowserFailures.normalize(error)

    def failed(self, exception: BaseException) -> AttemptResult:
        """Retain sanitized stack locations without source values, raw errors or local variables."""
        error = self.normalize(exception)
        cancelled = error.category == ErrorCategory.CANCELLATION
        if cancelled:
            self.control.cancellation.set()
        if not self.prepared.target_executions:
            committed = Publisher(self.service.database, self.service.identities).committed(
                self.attempt.id
            )
            if committed is not None:
                self.transition(
                    Outcome.SUCCEEDED,
                    "attempt.reconciled",
                    "Publication committed before execution reporting was interrupted",
                    details={
                        "publication_id": committed.publication_id,
                        "reporting_failure": type(exception).__name__,
                    },
                )
                if not self.control.cancellation.is_set() and self.control.search is not None:
                    self.control.search.notify()
                return AttemptResult(
                    attempt=self.attempt,
                    publication=committed,
                    stop_plan=True,
                    message="Publication committed; execution reporting was interrupted",
                )
        stack: list[JsonValue] = [
            {"file": frame.filename, "line": frame.lineno, "function": frame.name}
            for frame in traceback.extract_tb(exception.__traceback__)
        ]
        self.transition(
            Outcome.CANCELLED if cancelled else Outcome.FAILED,
            "attempt.stopped",
            str(error),
            category=error.category,
            details={"exception_type": type(exception).__name__, "traceback": stack},
        )
        return AttemptResult(
            attempt=self.attempt,
            category=error.category,
            message=str(error),
            stop_plan=isinstance(exception, (SQLAlchemyError, OSError)),
        )
