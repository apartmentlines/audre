"""Validate and execute ordered typed steps with simple conditions and bounded in-memory loops."""

from __future__ import annotations

from audre.diagnostics.logging import EventLogging

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError
from pydantic import BaseModel, ValidationError

from audre.domain.contracts import Event, JsonObject, Outcome, Plan, StepDefinition
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.models.service import ModelService
from audre.plans.ai import AISettings
from audre.plans.context import ExecutionContext
from audre.plans.references import References
from audre.plans.steps import RegisteredStep, StepLibrary


@dataclass(frozen=True)
class PreparedStep:
    """Hold resolved implementations and validated settings without executing any operation."""

    definition: StepDefinition
    registration: RegisteredStep
    settings: JsonObject


@dataclass(frozen=True)
class PreparedPlan:
    """A validated snapshot whose steps can be executed on a newly owned worker."""

    plan: Plan
    steps: tuple[PreparedStep, ...]
    target_executions: tuple[PreparedPlan, ...] = ()


@dataclass(frozen=True)
class PipelineResult:
    """Temporary step outputs requiring successful execution before publication."""

    outputs: dict[str, BaseModel]
    skipped: tuple[str, ...]
    final: BaseModel | None


class Pipeline:
    """Keep workflow control independent from model execution, browser ownership and publication."""

    def __init__(self, library: StepLibrary) -> None:
        self.library = library

    def prepare(self, plan: Plan, models: ModelService) -> PreparedPlan:
        """Resolve all known contracts/references and AI requirements before browser work."""
        snapshot = plan.model_copy(deep=True)
        prior: dict[str, type[BaseModel]] = {}
        steps: list[PreparedStep] = []
        for definition in snapshot.steps:
            registration = self.library.steps.resolve(definition.implementation)
            operation = registration.implementation
            if registration.kind != definition.kind:
                raise ConfigurationError("Step kind does not match its registered implementation")
            if registration.sites - set(snapshot.sites):
                raise ConfigurationError("Step requires a site not declared by its plan")
            if self.library.schemas.resolve(definition.input_schema) is not operation.input_type:
                raise ConfigurationError("Step input contract does not match its implementation")
            if self.library.schemas.resolve(definition.output_schema) is not operation.output_type:
                raise ConfigurationError("Step output contract does not match its implementation")
            try:
                settings = registration.settings_type.model_validate(
                    definition.settings
                ).model_dump(mode="json")
            except ValidationError as exc:
                raise ConfigurationError(
                    f"Step {definition.id} settings failed validation"
                ) from exc
            References.validate(definition.inputs, prior, loop=definition.loop is not None)
            self.inputs(definition, operation.input_type, snapshot, prior)
            self.static_inputs(definition, registration, snapshot)
            if definition.condition is not None:
                condition = definition.condition
                if condition.step not in prior:
                    raise ConfigurationError("Step condition requires a preceding output")
                References.validate_field(prior[condition.step], condition.field.split("."))
            if definition.loop is not None:
                References.validate_field(
                    operation.output_type, definition.loop.until_field.split(".")
                )
            if definition.kind == "ai":
                self.ai_requirements(definition, snapshot, models)
            prior[definition.id] = operation.output_type
            steps.append(PreparedStep(definition, registration, settings))
        return PreparedPlan(snapshot, tuple(steps))

    @staticmethod
    def static_inputs(definition: StepDefinition, registration: RegisteredStep, plan: Plan) -> None:
        """Run complete input validators when all values are already known from configuration."""
        if References.runtime_dependent(definition.inputs):
            return
        resolved = References.resolve(definition.inputs, plan, {})
        try:
            inputs = registration.implementation.input_type.model_validate(resolved)
        except ValidationError as exc:
            raise ConfigurationError("Step inputs failed their declared contract") from exc
        if registration.preflight is not None:
            registration.preflight(inputs, plan)

    @staticmethod
    def inputs(
        definition: StepDefinition,
        schema: type[BaseModel],
        plan: Plan,
        prior: dict[str, type[BaseModel]],
    ) -> None:
        """Check known fields/literals before resolving runtime output references."""
        document = schema.model_json_schema()
        required = set(document.get("required", []))
        if required - set(definition.inputs):
            raise ConfigurationError("Step inputs omit required contract fields")
        if document.get("additionalProperties") is False and set(definition.inputs) - set(
            document.get("properties", {})
        ):
            raise ConfigurationError("Step inputs contain undefined contract fields")
        for name, value in definition.inputs.items():
            field_schema = References.field_schema(schema, [name])
            if isinstance(value, str) and value.startswith("$steps."):
                path = value[1:].split(".")
                source = References.field_schema(prior[path[1]], path[2:])
                expected, observed = field_schema.get("type"), source.get("type")
                if (
                    isinstance(expected, str)
                    and isinstance(observed, str)
                    and expected != observed
                    and {expected, observed} != {"number", "integer"}
                ):
                    raise ConfigurationError("Step reference has an incompatible contract type")
            if References.runtime_dependent(value):
                continue
            resolved = References.resolve(value, plan, {})
            try:
                Draft202012Validator(field_schema | {"$defs": document.get("$defs", {})}).validate(
                    resolved
                )
            except SchemaError as exc:
                raise ConfigurationError("Step literal input failed its declared contract") from exc

    def ai_requirements(self, definition: StepDefinition, plan: Plan, models: ModelService) -> None:
        """Validate supplied tools and model capabilities without generating any model output."""
        if len(set(definition.tools)) != len(definition.tools):
            raise ConfigurationError("Step tools must be unique")
        options = AISettings.model_validate(definition.settings)
        if set(options.tool_settings) - set(definition.tools):
            raise ConfigurationError("Tool settings reference an unavailable step tool")
        for name in definition.tools:
            tool = self.library.tools.resolve(name)
            if tool.sites - set(plan.sites):
                raise ConfigurationError("Step tool requires a site not declared by its plan")
            try:
                tool.settings_type.model_validate(options.tool_settings.get(name, {}))
            except ValidationError as exc:
                raise ConfigurationError("Step tool settings failed validation") from exc
        models.validate(models.selection(definition), structured=True, tools=bool(definition.tools))

    @staticmethod
    def equal(left: object, right: object) -> bool:
        """Compare JSON values without Python's boolean/integer equality coercion."""
        return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)

    def execute(self, prepared: PreparedPlan, context: ExecutionContext) -> PipelineResult:
        """Execute one ordered attempt, discarding local intermediates on any failure."""
        if context.plan != prepared.plan:
            raise ConfigurationError("Prepared plan does not match its execution context")
        outputs: dict[str, BaseModel] = {}
        skipped: list[str] = []
        for step in prepared.steps:
            definition = step.definition
            runtime = context.step(definition, step.settings)
            runtime.check()
            condition = definition.condition
            if condition is not None:
                if condition.step not in outputs:
                    raise ConfigurationError("Step condition producer was skipped")
                value = References.path(
                    outputs[condition.step].model_dump(mode="json", by_alias=True),
                    condition.field.split("."),
                )
                if not self.equal(value, condition.equals):
                    skipped.append(definition.id)
                    runtime.diagnostics.emit(
                        Event(
                            occurred_at=datetime.now(UTC),
                            severity="info",
                            operation="step.skipped",
                            message="Step condition did not match",
                        )
                    )
                    continue
            outputs[definition.id] = self.run_step(step, context, outputs)
        return PipelineResult(outputs, tuple(skipped), outputs.get(prepared.plan.steps[-1].id))

    def run_step(
        self, prepared: PreparedStep, context: ExecutionContext, outputs: dict[str, BaseModel]
    ) -> BaseModel:
        """Repeat only within the configured bound and require its explicit stopping condition."""
        definition = prepared.definition
        operation = prepared.registration.implementation
        previous: JsonObject | None = None
        limit = definition.loop.max_iterations if definition.loop else 1
        for iteration in range(1, limit + 1):
            runtime = context.step(
                definition, prepared.settings, iteration=iteration, previous=previous
            )
            runtime.check()
            resolved = References.resolve(
                definition.inputs, context.plan, outputs, iteration=iteration, previous=previous
            )
            try:
                inputs = operation.input_type.model_validate(resolved)
            except ValidationError as exc:
                raise ConfigurationError(
                    "Resolved step inputs failed their declared contract"
                ) from exc
            runtime.diagnostics.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="info",
                    operation="step.started",
                    message="Step iteration started",
                    details={"iteration": iteration},
                )
            )
            started = monotonic()
            try:
                with EventLogging.bind(runtime.diagnostics):
                    output = operation.execute(inputs, runtime)
                if not isinstance(output, BaseModel):
                    raise AudreError("Step did not return a typed output")
                try:
                    validated = operation.output_type.model_validate(
                        output.model_dump(by_alias=True)
                    )
                except ValidationError as exc:
                    raise AudreError("Step output failed its declared contract") from exc
                runtime.check()
            except (Exception, KeyboardInterrupt) as exc:
                category = (
                    exc.category
                    if isinstance(exc, AudreError)
                    else (
                        ErrorCategory.CANCELLATION
                        if isinstance(exc, KeyboardInterrupt)
                        else ErrorCategory.HARD
                    )
                )
                runtime.diagnostics.emit(
                    Event(
                        occurred_at=datetime.now(UTC),
                        severity=(
                            "warning"
                            if category == ErrorCategory.AUTHENTICATION
                            else "info" if category == ErrorCategory.CANCELLATION else "error"
                        ),
                        operation="step.completed",
                        message="Step iteration interrupted",
                        category=category,
                        outcome=(
                            Outcome.CANCELLED
                            if category == ErrorCategory.CANCELLATION
                            else (
                                Outcome.AWAITING_LOGIN
                                if category == ErrorCategory.AUTHENTICATION
                                else Outcome.FAILED
                            )
                        ),
                        details={"iteration": iteration, "duration_seconds": monotonic() - started},
                    )
                )
                raise
            runtime.diagnostics.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="info",
                    operation="step.completed",
                    message="Step iteration completed",
                    outcome=Outcome.SUCCEEDED,
                    details={"iteration": iteration, "duration_seconds": monotonic() - started},
                )
            )
            previous = validated.model_dump(mode="json", by_alias=True)
            if definition.loop is None:
                return validated
            value = References.path(previous, definition.loop.until_field.split("."))
            if self.equal(value, definition.loop.equals):
                return validated
        raise AudreError("Step loop reached its iteration limit", ErrorCategory.EXHAUSTED)
