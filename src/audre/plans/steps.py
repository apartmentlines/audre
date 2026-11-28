"""Register typed step/tool implementations and bounded site collection operations."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from audre.domain.contracts import (
    CollectedRecord,
    Contract,
    JsonObject,
    Name,
    Nonempty,
    Plan,
    TrackingWindow,
    TargetResolution,
)
from audre.domain.errors import AuthenticationRequired, ConfigurationError
from audre.domain.interfaces import Site, StepContext, StepImplementation
from audre.domain.registry import Registry
from audre.sites.collection import CollectionBounds


class EmptySettings(Contract):
    """Explicitly declare that an operation accepts no settings."""


class CollectionRequest(Contract):
    """Select declared targets and an entity; traversal limits remain trusted step settings."""

    targets: list[Nonempty] = Field(min_length=1, max_length=1000)
    entity: Name

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        """Prevent repeated tool targets from multiplying a bounded collection."""
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("collection targets must be unique")
        return self


class CollectedRecords(Contract):
    """Temporary complete records suitable for later whole-plan validation/publication."""

    records: list[CollectedRecord] = Field(default_factory=list)
    targets: list[TargetResolution] = Field(default_factory=list)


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
        bounds = CollectionBounds.model_validate(context.settings)
        records: list[CollectedRecord] = []
        resolutions: list[TargetResolution] = []
        for target in request.targets:
            context.check()
            tracking = context.tracking.get((request.entity, target), TrackingWindow())
            settings: JsonObject = (
                bounds.model_dump(mode="json")
                | tracking.model_dump(mode="json")
                | {"entity": request.entity}
            )
            try:
                observed = self.site.collect(target, settings, context)
            except AuthenticationRequired as exc:
                raise AuthenticationRequired(str(exc), site=self.site.name) from exc
            resolved = {record.target for record in observed}
            if len(resolved) > 1:
                raise ConfigurationError(
                    "One collection target resolved to multiple target identities"
                )
            if resolved:
                resolutions.append(
                    TargetResolution(
                        entity=request.entity, requested=target, resolved=resolved.pop()
                    )
                )
            records.extend(observed)
        return CollectedRecords(records=records, targets=resolutions)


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
                    settings_type=CollectionBounds,
                    sites=frozenset({name}),
                    preflight=operation.validate_scope,
                    retry_safe=True,
                ),
            )
            library.tools.register(
                f"{name}_collect",
                RegisteredTool(
                    operation,
                    f"Read bounded {name} discussion threads from declared targets",
                    CollectionBounds,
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
