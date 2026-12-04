"""Provide worker-owned step capabilities and correlated diagnostics without publication access."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event as Cancellation, get_ident
from time import monotonic
from audre.config.entities import IdentityResolver
from audre.diagnostics.context import EventContext

from audre.domain.contracts import (
    AttemptId,
    Entity,
    Event,
    JsonObject,
    ModelSelection,
    Plan,
    RunId,
    StepDefinition,
)
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.interfaces import (
    CollectionBrowserOperations,
    EventSink,
    ModelExecutor,
    IdentityResolution,
    CommittedHistory,
)
from audre.domain.models import ModelRequest, ModelResult
from audre.models.service import ModelService
from audre.domain.retrieval import FeedTracking
from audre.sites.traversal import CollectionAttempt


class ScopedEvents:
    """Attach the current run, attempt, plan and step without retaining result values."""

    def __init__(self, destination: EventSink, context: StepRuntime) -> None:
        self.destination: EventSink = destination
        self.context: StepRuntime = context

    def emit(self, event: Event) -> None:
        """Reject cross-scope diagnostics and fill omitted ownership fields."""
        self.context.check_owner()
        if set(event.entities) - set(self.context.entities):
            raise AudreError("Step diagnostic references an undeclared entity")
        self.destination.emit(
            EventContext(
                run_id=self.context.run_id,
                attempt_id=self.context.attempt_id,
                profile=self.context.profile,
                plan=self.context.plan.name,
                step=self.context.definition.id,
                entities=tuple(self.context.entities),
            ).apply(event)
        )


class ScopedModels:
    """Apply effective step selection and diagnostic correlation at dynamic call boundaries."""

    def __init__(self, service: ModelService, context: StepRuntime) -> None:
        self.service: ModelService = service
        self.context: StepRuntime = context

    def request(self, request: ModelRequest) -> ModelResult:
        """Issue one model request on this worker and record usage without conversation values."""
        self.context.check()
        if request.selection != self.context.model_selection:
            raise ConfigurationError("Model request must use the effective step selection")
        metadata: JsonObject = {
            "provider": request.selection.provider,
            "model": request.selection.model,
        }
        self.context.diagnostics.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="model.selection",
                message="Model request configured",
                details=metadata
                | {
                    "tool_count": len(request.tools),
                    "structured": request.output_schema is not None,
                },
            )
        )
        self.context.diagnostics.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="info",
                operation="model.started",
                message="Model request started",
                details=metadata,
            )
        )
        started = monotonic()
        try:
            result = self.service.request(request)
        except (Exception, KeyboardInterrupt) as exc:
            self.context.diagnostics.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="error",
                    operation="model.completed",
                    message="Model request interrupted",
                    category=(
                        exc.category
                        if isinstance(exc, AudreError)
                        else (
                            ErrorCategory.CANCELLATION
                            if isinstance(exc, KeyboardInterrupt)
                            else ErrorCategory.HARD
                        )
                    ),
                    details=metadata
                    | {
                        "duration_seconds": monotonic() - started,
                        "failure_type": type(exc).__name__,
                    },
                )
            )
            raise
        self.context.diagnostics.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="error" if result.error else "info",
                operation="model.completed",
                message="Step model request completed",
                category=result.error.category if result.error else None,
                details={
                    "provider": request.selection.provider,
                    "model": request.selection.model,
                    "kind": result.kind,
                    "tool_calls": len(result.tool_calls),
                    "input_tokens": result.usage.input_tokens,
                    "output_tokens": result.usage.output_tokens,
                    "duration_seconds": monotonic() - started,
                },
            )
        )
        self.context.check()
        return result


@dataclass(kw_only=True)
class ExecutionContext:
    """Own invocation services in one worker; expose no session, transaction or publisher."""

    run_id: RunId
    attempt_id: AttemptId
    profile: str
    plan: Plan
    entities: Mapping[str, Entity]
    browsers: Mapping[str, CollectionBrowserOperations]
    temporary_directory: Path
    cancellation: Cancellation
    model_service: ModelService
    diagnostics: EventSink
    identities: IdentityResolution = field(default_factory=IdentityResolver)
    configuration: Mapping[str, JsonObject] = field(default_factory=dict)
    tracking: Mapping[tuple[str, str, str], Mapping[str, FeedTracking]] = field(
        default_factory=dict
    )
    history: CommittedHistory | None = None
    collection_attempt: CollectionAttempt = field(
        default_factory=lambda: CollectionAttempt(datetime.now(UTC))
    )
    owner: int = field(default_factory=get_ident)

    def step(
        self,
        definition: StepDefinition,
        settings: JsonObject,
        *,
        iteration: int = 1,
        previous: JsonObject | None = None,
    ) -> StepRuntime:
        """Bind effective settings and services to the current step/iteration."""
        context = StepRuntime(
            run_id=self.run_id,
            attempt_id=self.attempt_id,
            profile=self.profile,
            plan=self.plan,
            entities=self.entities,
            identities=self.identities,
            browsers=self.browsers,
            temporary_directory=self.temporary_directory,
            cancellation=self.cancellation,
            configuration=self.configuration,
            tracking=self.tracking,
            history=self.history,
            collection_attempt=self.collection_attempt,
            owner=self.owner,
            definition=definition,
            settings=settings,
            iteration=iteration,
            previous_output=previous,
            model_selection=self.model_service.selection(definition),
            models=self.model_service,
            diagnostics=self.diagnostics,
        )
        context.diagnostics = ScopedEvents(self.diagnostics, context)
        context.models = ScopedModels(self.model_service, context)
        return context


@dataclass(kw_only=True)
class StepRuntime:
    """Concrete synchronous capabilities handed to Python steps, AI control and tools."""

    run_id: RunId
    attempt_id: AttemptId
    profile: str
    plan: Plan
    definition: StepDefinition
    settings: JsonObject
    entities: Mapping[str, Entity]
    identities: IdentityResolution
    browsers: Mapping[str, CollectionBrowserOperations]
    temporary_directory: Path
    cancellation: Cancellation
    configuration: Mapping[str, JsonObject]
    tracking: Mapping[tuple[str, str, str], Mapping[str, FeedTracking]]
    history: CommittedHistory | None
    collection_attempt: CollectionAttempt
    model_selection: ModelSelection
    models: ModelExecutor
    diagnostics: EventSink
    owner: int
    iteration: int = 1
    previous_output: JsonObject | None = None

    def check_owner(self) -> None:
        """Reject cross-thread use before touching models, tools or diagnostics."""
        if self.owner != get_ident():
            raise AudreError("Step operations belong to their creating worker thread")

    def check(self) -> None:
        """Respect cancellation between meaningful operations without leaking browser objects."""
        self.check_owner()
        if self.cancellation.is_set():
            raise AudreError("Step execution cancelled", ErrorCategory.CANCELLATION)

    def with_settings(self, settings: JsonObject) -> StepRuntime:
        """Give a registered tool its validated settings without changing step ownership."""
        self.check()
        return replace(self, settings=settings)
