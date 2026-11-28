"""Execute independently owned plan attempts and publish only complete successful collections."""

from __future__ import annotations

import os
import socket
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Event as Cancellation, Lock
from uuid import uuid4

from playwright.sync_api import TimeoutError as BrowserTimeout
from pydantic import Field, JsonValue

from audre.browser.login import LoginAssistance
from audre.browser.pacing import PacingPolicy
from audre.browser.service import LoginService
from audre.browser.session import BrowserSession, BrowserWorker
from audre.config.credentials import Credentials, SITE_CREDENTIALS
from audre.config.entities import EntityLoader, IdentityResolver
from audre.config.loader import ConfigurationLoader
from audre.config.paths import Setup
from audre.config.runtime import RunOverrides
from audre.diagnostics.events import AuditLifecycle, EventWriter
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
from audre.models.service import ModelService
from audre.plans.context import ExecutionContext
from audre.plans.pipeline import Pipeline, PreparedPlan
from audre.plans.preflight import Preflight, PreparedProfile, TrackingReader
from audre.plans.recovery import CrashRecovery
from audre.plans.retry import RetryPolicy
from audre.plans.steps import CollectedRecords, StepLibrary
from audre.plans.temporary import TemporaryWorkspace
from audre.sites.registry import Sites
from audre.storage.locks import Ownership
from audre.storage.publication import PublicationContext, PublicationResult, Publisher


class AttemptResult(Contract):
    """Return one independently recorded terminal outcome without collected payloads."""

    attempt: PlanAttempt
    publication: PublicationResult | None = None
    category: ErrorCategory | None = None
    message: str


class RunResult(Contract):
    """Summarize a profile while retaining every plan's distinct warning/failure outcome."""

    run: ProfileRun
    attempts: list[AttemptResult] = Field(default_factory=list)


@dataclass
class RunControl:
    """Share only cancellation and serialized human assistance across workers."""

    cancellation: Cancellation
    interactive: bool = False
    notify: Callable[[str], None] | None = None
    assistance: Lock = field(default_factory=Lock)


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
        self.setup = setup
        self.credentials = credentials
        self.writer = writer
        self.database = writer.database
        self.sites = sites or Sites.builtins()
        self.library = library or StepLibrary.builtins(self.sites)
        self.models = models or ModelService(credentials, settings=setup.settings.models)
        self.identities = identities or IdentityResolver()
        self.pipeline = Pipeline(self.library)
        self.configuration = ConfigurationLoader(setup.paths.config_dir)
        self.preflight = Preflight(
            self.configuration,
            EntityLoader(setup.paths.config_dir),
            self.identities,
            self.sites,
            self.pipeline,
            self.models,
            self.database,
        )
        self.audit = AuditLifecycle(writer)
        self.worker_factory = worker_factory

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
    ) -> RunResult:
        """Decline profile overlap immediately and keep every plan's commit independent."""
        path = self.configuration.path("profiles", profile).resolve()
        with Ownership(self.database).profile(path):
            prepared = self.validate(profile, overrides)
            CrashRecovery(self.writer).reconcile(str(path), socket.gethostname(), datetime.now(UTC))
            TemporaryWorkspace.cleanup_abandoned(self.setup.paths.cache_dir)
            run = self.audit.start_run(
                profile,
                str(path),
                os.getpid(),
                socket.gethostname(),
                str(uuid4()),
                datetime.now(UTC),
            )
            control = RunControl(cancellation or Cancellation(), interactive, notify)
            metadata = RuntimeMetadata.snapshot(self.setup)
            metadata["profile"] = prepared.profile.model_dump(mode="json")
            self.writer.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="info",
                    operation="run.configuration",
                    message="Execution versions and settings",
                    run_id=run.id,
                    profile=profile,
                    details=metadata,
                )
            )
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
                    details={"plans": len(results)},
                )
            )
            return RunResult(run=run, attempts=results)

    def dispatch(
        self, prepared: PreparedProfile, run: ProfileRun, control: RunControl
    ) -> list[AttemptResult]:
        """Create browser and ORM owners inside each worker; joins never transfer their handles."""

        def execute(plan: PreparedPlan) -> AttemptResult:
            return AttemptExecutor(self, prepared, plan, run, control).run()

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
    ) -> None:
        self.service = service
        self.profile = profile
        self.prepared = plan
        self.profile_run = run
        self.control = control
        self.plan = plan.plan
        self.entities: dict[str, Entity] = {
            name: profile.entities[name].model_copy(deep=True) for name in self.plan.entities
        }
        self.attempt = service.audit.start_attempt(
            run, self.plan.name, self.plan.entities, datetime.now(UTC)
        )
        self.retry = RetryPolicy(service.setup.settings.execution, service.library)
        self.login = LoginAssistance()
        self.auth_recoveries = 0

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

    def run(self) -> AttemptResult:
        """Close temporary and browser resources before committing any complete result."""
        try:
            self.check()
            with self.service.worker_factory() as worker:
                browsers = self.browsers(worker)
                collection = self.execute(browsers)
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
            publication = Publisher(self.service.database, self.service.identities).publish(
                collection.records,
                self.entities,
                PublicationContext(
                    run_id=self.profile_run.id,
                    attempt_id=self.attempt.id,
                    profile=self.profile_run.profile,
                    plan=self.plan.name,
                ),
                datetime.now(UTC),
                cancellation=self.control.cancellation,
                targets=collection.targets,
            )
        except (Exception, KeyboardInterrupt) as exc:
            return self.failed(exc)
        self.transition(
            Outcome.SUCCEEDED,
            "attempt.completed",
            "Whole plan published successfully",
            details={
                "publication_id": publication.publication_id,
                "inserted": publication.inserted,
                "updated": publication.updated,
                "unchanged": publication.unchanged,
                "skipped": publication.skipped,
            },
        )
        return AttemptResult(
            attempt=self.attempt, publication=publication, message="Plan completed"
        )

    def browsers(self, worker: BrowserWorker) -> dict[str, BrowserSession]:
        """Open each declared site on this worker with independent visibility and pacing."""
        browsers: dict[str, BrowserSession] = {}
        for name in self.plan.sites:
            self.check()
            browser = worker.session(
                LoginService.storage_directory(
                    self.service.setup.paths.state_dir, self.profile.profile.name, name
                ),
                PacingPolicy(self.profile.profile.pacing, cancellation=self.control.cancellation),
                headless=self.profile.profile.headless,
                settings=self.service.setup.settings.browser,
            )
            browsers[name] = browser.__enter__()
        return browsers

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
            except (AudreError, BrowserTimeout) as exc:
                error = self.normalize(exc)
                delay = self.retry.delay(error, attempts, waited, self.prepared)
                self.transition(
                    Outcome.RETRYING,
                    "attempt.retry",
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
                self.transition(
                    Outcome.RUNNING, "attempt.restarted", "Retrying safe plan from its beginning"
                )

    def pipeline(self, browsers: dict[str, BrowserSession]) -> CollectedRecords:
        """Snapshot committed windows and discard temporary outputs before returning values."""
        tracking = TrackingReader(self.service.database, self.service.sites).read(self.prepared)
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
                tracking=tracking,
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
        """Attempt supplied credentials once, serialize private assistance, and require verification."""
        if error.site not in browsers:
            raise AudreError(
                "Authentication interruption did not identify an owned site"
            ) from error
        self.transition(
            Outcome.AWAITING_LOGIN,
            "authentication.required",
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
                    f"{site.name}: login required. Complete private browser login if it opens, then close its window."
                )
            outcome = self.login.ensure(
                site, browsers[error.site], credentials, interactive=self.control.interactive
            )
        self.check()
        if outcome != Outcome.SUCCEEDED:
            return False
        self.transition(
            Outcome.RUNNING, "authentication.recovered", "Saved login verified", site=site.name
        )
        if not self.retry.safe(self.prepared):
            raise AudreError("Login recovered but this plan contains operations unsafe to replay")
        if not self.profile.profile.headless:
            browsers[error.site].relaunch(headless=False)
        return True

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

    def check(self) -> None:
        """Respect cancellation between owned resources and before publication."""
        if self.control.cancellation.is_set():
            raise AudreError("Profile run cancelled", ErrorCategory.CANCELLATION)

    @staticmethod
    def normalize(error: BaseException) -> AudreError:
        """Classify known timeouts; unexpected exceptions remain hard failures with safe descriptions."""
        if isinstance(error, AudreError):
            return error
        if isinstance(error, KeyboardInterrupt):
            return AudreError("Profile run cancelled", ErrorCategory.CANCELLATION)
        if isinstance(error, BrowserTimeout):
            return AudreError("Browser operation timed out", ErrorCategory.TRANSIENT)
        return AudreError(f"Unexpected {type(error).__name__}; inspect local diagnostics")

    def failed(self, exception: BaseException) -> AttemptResult:
        """Retain sanitized stack locations without source values, raw provider errors or local variables."""
        error = self.normalize(exception)
        cancelled = error.category == ErrorCategory.CANCELLATION
        if cancelled:
            self.control.cancellation.set()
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
        return AttemptResult(attempt=self.attempt, category=error.category, message=str(error))
