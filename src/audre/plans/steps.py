"""Register typed step/tool implementations and coupled site collection operations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from collections.abc import Callable
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator
from audre.diagnostics.context import BoundEvents, EventContext
from audre.diagnostics.logging import EventLogging

from audre.domain.contracts import (
    CollectedRecord,
    Contract,
    Event,
    Name,
    Nonempty,
    Plan,
    TargetResolution,
)
from audre.domain.errors import AuthenticationRequired, ConfigurationError
from audre.domain.interfaces import Site, StepContext, StepImplementation
from audre.domain.registry import Registry
from audre.domain.retrieval import CollectionCompletion, TargetCollection


class EmptySettings(Contract):
    """Explicitly declare that an operation accepts no settings."""


class CollectionRequest(Contract):
    """Select declared targets and an entity; coverage policy remains trusted step settings."""

    targets: list[Nonempty] = Field(min_length=1, max_length=1000)
    entity: Name

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        """Prevent duplicate targets within a collection request."""
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("collection targets must be unique")
        return self


class CollectedRecords(Contract):
    """Temporary records requiring final target pipeline validation before publication."""

    records: list[CollectedRecord] = Field(default_factory=list)
    targets: list[TargetResolution] = Field(default_factory=list)
    collections: list[CollectionCompletion] = Field(default_factory=list)


class CollectSiteStep:
    """Use one registered site's read-only mechanics within the plan's declared scope."""

    input_type = CollectionRequest
    output_type = CollectedRecords

    def __init__(self, site: Site) -> None:
        self.site = site

    def validate_scope(self, inputs: BaseModel, plan: Plan) -> None:
        """Check collection scope during preflight and again for dynamically supplied tool inputs."""
        request = CollectionRequest.model_validate(inputs)
        if request.entity not in plan.entities:
            raise ConfigurationError("Collection references an undeclared entity")
        if self.site.name not in plan.sites:
            raise ConfigurationError("Collection references an undeclared site")
        if set(request.targets) - set(plan.targets):
            raise ConfigurationError("Collection references an undeclared target")
        canonical = [self.site.canonical_target(target) for target in request.targets]
        if len(set(canonical)) != len(canonical):
            raise ConfigurationError("Collection targets resolve to duplicate identities")

    def execute(self, inputs: BaseModel, context: StepContext) -> CollectedRecords:
        """Collect into memory using committed tracking inputs, without publication authority."""
        request = CollectionRequest.model_validate(inputs)
        context.check()
        self.validate_scope(request, context.plan)
        if request.entity not in context.entities:
            raise ConfigurationError("Collection references an undeclared entity")
        if self.site.name not in context.browsers:
            raise ConfigurationError("Collection references an unowned site")
        self.site.validate_entity(context.entities[request.entity], context.identities)
        settings = self.site.collection_settings.model_validate(context.settings).model_dump(
            mode="json"
        )
        records: list[CollectedRecord] = []
        resolutions: list[TargetResolution] = []
        completions: list[CollectionCompletion] = []
        for target in request.targets:
            context.check()
            context.collection_attempt.require_policy(
                request.entity, self.site.name, self.site.canonical_target(target), settings
            )
            observed = context.collection_attempt.collected(request.entity, self.site.name, target)
            if observed is None:
                sink = BoundEvents(
                    context.diagnostics,
                    EventContext(site=self.site.name, entities=(request.entity,)),
                )
                started = monotonic()
                sink.emit(
                    Event(
                        occurred_at=datetime.now(UTC),
                        severity="info",
                        operation="collection.target.started",
                        message="Collection target started",
                        details={"target": self.site.canonical_target(target)},
                    )
                )
                try:
                    with EventLogging.bind(sink):
                        result = self.site.collect(
                            target, context.entities[request.entity], settings, context
                        )
                except AuthenticationRequired as exc:
                    raise AuthenticationRequired(str(exc), site=self.site.name) from exc
                observed = TargetCollection.model_validate(result.model_dump())
                completion = observed.completion
                if (
                    completion.scope.entity != request.entity
                    or completion.scope.site != self.site.name
                    or completion.requested_target != target
                    or completion.run_start != context.collection_attempt.run_start
                    or self.site.canonical_target(completion.scope.target)
                    != completion.scope.target
                ):
                    raise ConfigurationError(
                        "Collection evidence exceeds its requested source scope"
                    )
                context.collection_attempt.remember(observed)
                sink.emit(
                    Event(
                        occurred_at=datetime.now(UTC),
                        severity="info",
                        operation="collection.target.completed",
                        message="Collection target complete; observations await publication",
                        details={
                            "target": completion.scope.target,
                            "records": len(observed.records),
                            "duration_seconds": monotonic() - started,
                            "commit_outcome": "staged",
                        },
                    )
                )
            completion = observed.completion
            if completion.requested_target != target:
                raise ConfigurationError(
                    "Collection target aliases repeat an already completed source scope"
                )
            resolutions.append(
                TargetResolution(
                    entity=request.entity, requested=target, resolved=completion.scope.target
                )
            )
            completions.append(completion)
            records.extend(observed.records)
        return CollectedRecords(records=records, targets=resolutions, collections=completions)


@dataclass(frozen=True)
class RegisteredStep:
    """Bind a Python or AI implementation to explicit settings and semantic contracts."""

    implementation: StepImplementation
    kind: Literal["python", "ai"] = "python"
    settings_type: type[BaseModel] = EmptySettings
    sites: frozenset[str] = frozenset()
    preflight: Callable[[BaseModel, Plan], None] | None = None
    retry_safe: bool = False


@dataclass(frozen=True)
class RegisteredTool:
    """Expose an explicitly registered operation with its description and typed settings."""

    implementation: StepImplementation
    description: str
    settings_type: type[BaseModel] = EmptySettings
    sites: frozenset[str] = frozenset()
    retry_safe: bool = False


class StepLibrary:
    """Keep schema, implementation and tool registrations explicit and independently replaceable."""

    def __init__(self) -> None:
        self.schemas = Registry[type[BaseModel]]("step schema")
        self.steps = Registry[RegisteredStep]("step implementation")
        self.tools = Registry[RegisteredTool]("step tool")

    @classmethod
    def builtins(cls, sites: Registry[Site]) -> StepLibrary:
        """Register generic collection operations for the explicitly registered sites."""
        from audre.plans.ai import AIImplementation, AISettings

        library = cls()
        library.schemas.register("collection_request", CollectionRequest)
        library.schemas.register("collected_records", CollectedRecords)
        for name in sites.names():
            operation = CollectSiteStep(sites.resolve(name))
            library.steps.register(
                f"{name}_collect",
                RegisteredStep(
                    operation,
                    settings_type=operation.site.collection_settings,
                    sites=frozenset({name}),
                    preflight=operation.validate_scope,
                    retry_safe=True,
                ),
            )
            library.tools.register(
                f"{name}_collect",
                RegisteredTool(
                    operation,
                    f"Complete all required {name} collection passes for every requested target",
                    operation.site.collection_settings,
                    frozenset({name}),
                    retry_safe=True,
                ),
            )
        library.steps.register(
            "ai_collect",
            RegisteredStep(
                AIImplementation(CollectionRequest, CollectedRecords, library.tools),
                "ai",
                AISettings,
                retry_safe=True,
            ),
        )
        return library
