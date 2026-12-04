"""Verify semantic step replacement, bounded workflow control and worker-owned AI tool dispatch."""

from __future__ import annotations

from typing import override

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event as Cancellation, get_ident
from uuid import uuid4

import pytest
from pydantic import BaseModel

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.config.credentials import Credentials
from audre.config.settings import ModelsSettings
from audre.domain.contracts import AttemptId, Contract, Event, Plan, RunId
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.interfaces import Provider, StepContext
from audre.domain.models import (
    ModelCapabilities,
    ModelFailure,
    ModelMessage,
    ModelRequest,
    ModelResult,
    ToolCall,
)
from audre.domain.registry import Registry
from audre.models.service import ModelService
from audre.plans.ai import AIImplementation, AISettings
from audre.plans.context import ExecutionContext
from audre.plans.pipeline import Pipeline
from audre.plans.steps import RegisteredStep, StepLibrary
from audre.plans.tools import EmptySettings, RegisteredTool


class Numbers(Contract):
    """The values whose arithmetic sum is required by both implementations."""

    values: list[int]


class Total(Contract):
    """The arithmetic result, with identical meaning for Python and AI steps."""

    total: int


class Sum:
    """Deterministic semantic reference implementation and explicitly registered model tool."""

    input_type: type[Numbers] = Numbers
    output_type: type[Total] = Total

    def __init__(self) -> None:
        self.threads: list[int] = []

    def execute(self, inputs: BaseModel, context: StepContext) -> Total:
        """Calculate the required total on the current worker."""
        context.check()
        self.threads.append(get_ident())
        return Total(total=sum(Numbers.model_validate(inputs).values))


class Double:
    """Consume the same upstream contract regardless of how its value was obtained."""

    input_type: type[Total] = Total
    output_type: type[Total] = Total

    def execute(self, inputs: BaseModel, context: StepContext) -> Total:
        """Compute a downstream value whose correctness depends on upstream semantics."""
        del context
        return Total(total=Total.model_validate(inputs).total * 2)


class Increment:
    """Use the immediately preceding in-memory iteration without durable resume state."""

    input_type: type[Total] = Total
    output_type: type[Total] = Total

    def execute(self, inputs: BaseModel, context: StepContext) -> Total:
        """Advance from the input seed or this attempt's last validated output."""
        previous = (
            Total.model_validate(context.previous_output)
            if context.previous_output
            else Total.model_validate(inputs)
        )
        return Total(total=previous.total + 1)


class ScriptedProvider:
    """Control model choices in workflow tests; production translation is tested separately."""

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []
        self.mode: str = "tool"

    def capabilities(self, model: str) -> ModelCapabilities:
        """Expose the fixture's supported contract without contacting an external account."""
        del model
        return ModelCapabilities(structured_output=True, tools=True, structured_tools=True)

    def request(self, request: ModelRequest) -> ModelResult:
        """Select a supplied tool, consume its result, or exercise an explicit failure mode."""
        self.requests.append(request)
        if self.mode == "direct":
            values = json.loads(request.messages[-1].text)["values"]
            return ModelResult(kind="output", output={"total": sum(values)})
        if self.mode == "invalid":
            return ModelResult(kind="output", output={"total": "invalid"})
        if self.mode == "failure":
            return ModelResult(
                kind="error",
                error=ModelFailure(
                    category=ErrorCategory.TRANSIENT,
                    message="Fixture model temporarily unavailable",
                    retry_after=7,
                ),
            )
        if request.messages[-1].role == "tool" and self.mode != "forever":
            return ModelResult(kind="output", output=request.messages[-1].tool_results[0].value)
        inputs = json.loads(request.messages[1].text)["inputs"]
        name = "unavailable" if self.mode == "unavailable" else request.tools[0].name
        return ModelResult(
            kind="tools",
            tool_calls=[ToolCall(id=f"call-{len(self.requests)}", name=name, arguments=inputs)],
        )


class PipelineFixture:
    """Assemble real pipeline services around deterministic semantic examples."""

    def __init__(self, directory: Path) -> None:
        self.directory: Path = directory
        self.events: list[Event] = []
        self.provider: ScriptedProvider = ScriptedProvider()
        providers = Registry[Provider]("provider")
        providers.register("fixture", self.provider)
        self.models: ModelService = ModelService(
            Credentials({}),
            providers,
            settings=ModelsSettings(provider="fixture", model="fixture-model"),
        )
        self.sum: Sum = Sum()
        self.library: StepLibrary = StepLibrary()
        self.library.schemas.register("numbers", Numbers)
        self.library.schemas.register("total", Total)
        self.library.steps.register("sum", RegisteredStep(self.sum))
        self.library.steps.register("double", RegisteredStep(Double()))
        self.library.steps.register("increment", RegisteredStep(Increment()))
        self.library.tools.register("sum", RegisteredTool(self.sum, "Return the arithmetic sum"))
        self.library.steps.register(
            "ai_sum",
            RegisteredStep(AIImplementation(Numbers, Total, self.library.tools), "ai", AISettings),
        )
        self.pipeline: Pipeline = Pipeline(self.library)

    def emit(self, event: Event) -> None:
        """Retain correlated fixture metrics, not source values or model conversations."""
        self.events.append(event)

    def context(self, plan: Plan) -> ExecutionContext:
        """Create fresh attempt identity and worker ownership for each execution."""
        return ExecutionContext(
            run_id=RunId(value=uuid4()),
            attempt_id=AttemptId(value=uuid4()),
            profile="fixture",
            plan=plan,
            entities={},
            browsers={},
            temporary_directory=self.directory,
            cancellation=Cancellation(),
            model_service=self.models,
            diagnostics=self,
        )

    @staticmethod
    def plan(values: list[int], *, ai: bool = False) -> Plan:
        """Use identical declared contracts and downstream inputs for either implementation."""
        return Plan.model_validate(
            {
                "name": "arithmetic",
                "steps": [
                    {
                        "id": "measure",
                        "kind": "ai" if ai else "python",
                        "implementation": "ai_sum" if ai else "sum",
                        "input_schema": "numbers",
                        "output_schema": "total",
                        "inputs": {"values": values},
                        "objective": "Return the arithmetic sum" if ai else None,
                        "tools": ["sum"] if ai else [],
                    },
                    {
                        "id": "finish",
                        "kind": "python",
                        "implementation": "double",
                        "input_schema": "total",
                        "output_schema": "total",
                        "inputs": {"total": "$steps.measure.total"},
                    },
                ],
            }
        )


@pytest.mark.parametrize("values, expected", [([], 0), ([1, 2, 3], 12), ([-5, 2, 9], 12)])
def test_python_replaces_ai_without_changing_downstream_meaning(
    tmp_path: Path, values: list[int], expected: int
) -> None:
    """Compare semantic outcomes, actual tool use and downstream arithmetic across replacements."""
    fixture = PipelineFixture(tmp_path)
    for ai in (True, False):
        plan = fixture.plan(values, ai=ai)
        context = fixture.context(plan)
        result = fixture.pipeline.execute(fixture.pipeline.prepare(plan, fixture.models), context)
        assert result.final == Total(total=expected)
        assert result.outputs["measure"] == Total(total=sum(values))
        assert all(
            event.run_id == context.run_id and event.attempt_id == context.attempt_id
            for event in fixture.events
            if event.run_id == context.run_id
        )
    assert len(fixture.provider.requests) == 2
    assert fixture.sum.threads == [get_ident(), get_ident()]
    assert all(
        event.plan == "arithmetic" and event.step in {"measure", "finish"}
        for event in fixture.events
    )
    assert all(
        "values" not in event.details and "messages" not in event.details
        for event in fixture.events
    )


def test_conditions_bounded_loops_and_missing_skipped_outputs(tmp_path: Path) -> None:
    """Execute explicit stopping conditions and reject dependent reads from skipped producers."""
    fixture = PipelineFixture(tmp_path)
    plan = Plan.model_validate(
        {
            "name": "looping",
            "steps": [
                {
                    "id": "count",
                    "kind": "python",
                    "implementation": "increment",
                    "input_schema": "total",
                    "output_schema": "total",
                    "inputs": {"total": 0},
                    "loop": {"max_iterations": 3, "until_field": "total", "equals": 3},
                },
                {
                    "id": "finish",
                    "kind": "python",
                    "implementation": "double",
                    "input_schema": "total",
                    "output_schema": "total",
                    "inputs": {"total": "$steps.count.total"},
                    "condition": {"step": "count", "field": "total", "equals": 3},
                },
            ],
        }
    )
    result = fixture.pipeline.execute(
        fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
    )
    assert result.final == Total(total=6)
    assert [
        event.details["iteration"]
        for event in fixture.events
        if event.step == "count" and event.operation == "step.completed"
    ] == [1, 2, 3]
    assert plan.steps[1].condition is not None
    plan.steps[1].condition.equals = 4
    result = fixture.pipeline.execute(
        fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
    )
    assert result.final is None and result.skipped == ("finish",)
    following = plan.steps[1].model_copy(deep=True)
    following.id, following.condition, following.inputs = (
        "dependent",
        None,
        {"total": "$steps.finish.total"},
    )
    plan.steps.append(following)
    with pytest.raises(ConfigurationError, match="skipped"):
        fixture.pipeline.execute(
            fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
        )
    assert plan.steps[0].loop is not None
    plan.steps[0].loop.max_iterations = 2
    with pytest.raises(AudreError, match="iteration limit") as failure:
        fixture.pipeline.execute(
            fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
        )
    assert failure.value.category == ErrorCategory.EXHAUSTED


@pytest.mark.parametrize(
    "mode, message",
    [
        ("invalid", "AI output"),
        ("failure", "temporarily unavailable"),
        ("unavailable", "outside this step"),
        ("forever", "model-request limit"),
    ],
)
def test_ai_failure_modes_are_bounded_and_never_return_partial_results(
    tmp_path: Path, mode: str, message: str
) -> None:
    """Invalid output, tool scope, transient model errors and repeated requests stop the step."""
    fixture = PipelineFixture(tmp_path)
    fixture.provider.mode = mode
    plan = fixture.plan([1, 2], ai=True)
    plan.steps[0].settings = {"max_model_requests": 2}
    with pytest.raises(AudreError, match=message):
        fixture.pipeline.execute(
            fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
        )
    assert len(fixture.provider.requests) <= 2
    assert not any(event.step == "finish" for event in fixture.events)


def test_tool_limits_cancellation_and_worker_ownership(tmp_path: Path) -> None:
    """Bound tool dispatch separately and reject cancelled or foreign-worker capabilities."""
    fixture = PipelineFixture(tmp_path)
    plan = fixture.plan([1], ai=True)
    plan.steps[0].settings = {"max_tool_calls": 0}
    context = fixture.context(plan)
    prepared = fixture.pipeline.prepare(plan, fixture.models)
    with pytest.raises(AudreError, match="tool-call limit"):
        fixture.pipeline.execute(prepared, context)
    assert fixture.sum.threads == []
    context.cancellation.set()
    with pytest.raises(AudreError, match="cancelled"):
        fixture.pipeline.execute(prepared, context)
    context.cancellation.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(AudreError, match="worker thread"):
            pool.submit(fixture.pipeline.execute, prepared, context).result()


@pytest.mark.parametrize(
    "change", ["forward", "field", "input", "schema", "implementation", "tool"]
)
def test_preflight_rejects_known_invalid_plans_before_operations(
    tmp_path: Path, change: str
) -> None:
    """Fail missing contracts, references, literal types and tool registrations before model work."""
    fixture = PipelineFixture(tmp_path)
    plan = fixture.plan([1, 2], ai=True)
    if change == "forward":
        plan.steps[0].inputs = {"values": "$steps.finish.total"}
    elif change == "field":
        plan.steps[1].inputs = {"total": "$steps.measure.missing"}
    elif change == "input":
        plan.steps[0].inputs = {"values": "not-a-list"}
    elif change == "schema":
        plan.steps[0].input_schema = "total"
    elif change == "implementation":
        plan.steps[0].implementation = "unknown"
    else:
        plan.steps[0].tools = ["unknown"]
    with pytest.raises(ConfigurationError):
        fixture.pipeline.prepare(plan, fixture.models)
    assert fixture.provider.requests == [] and fixture.sum.threads == []


class BrowserRead:
    """Read a controlled page through the owned browser capability on an AI-selected tool call."""

    input_type: type[EmptySettings] = EmptySettings
    output_type: type[Total] = Total

    def execute(self, inputs: BaseModel, context: StepContext) -> Total:
        """Read only the registered fixture selector; the model cannot choose arbitrary actions."""
        del inputs
        context.check()
        return Total(total=int(context.browsers["fixture"].text("#value")))


class ModelSum(Sum):
    """Use Python control flow while explicitly invoking the shared model boundary."""

    @override
    def execute(self, inputs: BaseModel, context: StepContext) -> Total:
        """Pass the effective selection and propagate normalized model failures."""
        result = context.models.request(
            ModelRequest(
                selection=context.model_selection,
                messages=[ModelMessage(role="user", text=inputs.model_dump_json())],
                output_schema=Total.model_json_schema(),
            )
        )
        if result.error:
            raise AudreError(result.error.message, result.error.category, result.error.retry_after)
        return Total.model_validate(result.output)


def test_python_model_calls_use_step_selection_and_validate_only_when_needed(
    tmp_path: Path,
) -> None:
    """Model-free Python works without defaults; dynamic calls use overrides and require their key."""
    fixture = PipelineFixture(tmp_path)
    plan = fixture.plan([2, 3])
    empty = ModelService(Credentials({}))
    context = fixture.context(plan)
    context.model_service = empty
    assert fixture.pipeline.execute(fixture.pipeline.prepare(plan, empty), context).final == Total(
        total=10
    )
    fixture.library.steps.register("model_sum", RegisteredStep(ModelSum()))
    plan.steps[0].implementation = "model_sum"
    plan.steps[0].model = "step-model"
    fixture.provider.mode = "direct"
    result = fixture.pipeline.execute(
        fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
    )
    assert result.final == Total(total=10)
    assert fixture.provider.requests[0].selection.model == "step-model"
    plan.steps[0].provider, plan.steps[0].model = "openai", "gpt-4.1-mini"
    context = fixture.context(plan)
    context.model_service = empty
    prepared = fixture.pipeline.prepare(plan, empty)
    with pytest.raises(AudreError, match="Missing required credential") as failure:
        fixture.pipeline.execute(prepared, context)
    assert failure.value.category == ErrorCategory.CONFIGURATION


def test_conversation_budget_tool_failure_and_reference_types(tmp_path: Path) -> None:
    """Stop oversized conversations, preserve tool error categories and reject known type conflicts."""
    fixture = PipelineFixture(tmp_path)
    plan = fixture.plan([1], ai=True)
    plan.steps[0].objective = "Fixture " * 500
    plan.steps[0].settings = {"max_conversation_bytes": 1024}
    with pytest.raises(AudreError, match="byte budget"):
        fixture.pipeline.execute(
            fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
        )
    assert fixture.provider.requests == []

    class FailingSum(Sum):
        """Model an actual read interruption that the plan runner must handle."""

        @override
        def execute(self, inputs: BaseModel, context: StepContext) -> Total:
            raise AudreError("Fixture read temporarily unavailable", ErrorCategory.TRANSIENT, 3)

    fixture.library.tools.register("failing", RegisteredTool(FailingSum(), "Read fixture"))
    plan = fixture.plan([1], ai=True)
    plan.steps[0].tools = ["failing"]
    with pytest.raises(AudreError, match="Fixture read") as failure:
        fixture.pipeline.execute(
            fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
        )
    assert failure.value.category == ErrorCategory.TRANSIENT and failure.value.retry_after == 3
    assert len(fixture.provider.requests) == 1
    plan = fixture.plan([1])
    plan.steps[1].implementation = "sum"
    plan.steps[1].input_schema = "numbers"
    plan.steps[1].inputs = {"values": "$steps.measure.total"}
    with pytest.raises(ConfigurationError, match="incompatible contract type"):
        fixture.pipeline.prepare(plan, fixture.models)


def test_collection_preflight_limits_targets_entities_and_sites(tmp_path: Path) -> None:
    """Registered collectors validate configured scope before obtaining browser capabilities."""
    from audre.plans.steps import CollectSiteStep, CollectionRequest
    from audre.sites.facebook import Facebook
    from audre.sites.registry import Sites

    library = StepLibrary.builtins(Sites.builtins())
    pipeline = Pipeline(library)
    models = ModelService(Credentials({}))
    plan = Plan.model_validate(
        {
            "name": "collect",
            "sites": ["facebook"],
            "entities": ["discussions"],
            "targets": ["https://www.facebook.com/groups/123/"],
            "steps": [
                {
                    "id": "read",
                    "kind": "python",
                    "implementation": "facebook_collect",
                    "input_schema": "collection_request",
                    "output_schema": "collected_records",
                    "inputs": {"entity": "discussions", "targets": "$plan.targets"},
                }
            ],
        }
    )
    assert pipeline.prepare(plan, models).steps[0].settings["historical_backstop_days"] == 3
    plan.steps[0].inputs["entity"] = "outside"
    with pytest.raises(ConfigurationError, match="undeclared entity"):
        pipeline.prepare(plan, models)
    plan.steps[0].inputs["entity"] = "discussions"
    plan.steps[0].inputs["targets"] = ["https://www.facebook.com/groups/456/"]
    with pytest.raises(ConfigurationError, match="undeclared target"):
        pipeline.prepare(plan, models)
    fixture = PipelineFixture(tmp_path)
    runtime = fixture.context(plan).step(plan.steps[0], {})
    with pytest.raises(ConfigurationError, match="undeclared target"):
        CollectSiteStep(Facebook()).execute(
            CollectionRequest(
                entity="discussions", targets=["https://www.facebook.com/groups/456/"]
            ),
            runtime,
        )
    plan.sites = []
    with pytest.raises(ConfigurationError, match="site not declared"):
        pipeline.prepare(plan, models)


@pytest.mark.browser
def test_ai_tool_uses_owned_headless_browser_and_direct_model_backend(tmp_path: Path) -> None:
    """Exercise AI browser dispatch and an actual synchronous SDK call in a Playwright worker."""
    from .test_models import MODELS, ProviderFixture

    fixture = PipelineFixture(tmp_path)
    fixture.library.schemas.register("empty", EmptySettings)
    fixture.library.tools.register(
        "read_page", RegisteredTool(BrowserRead(), "Read the fixture number")
    )
    fixture.library.steps.register(
        "ai_read",
        RegisteredStep(
            AIImplementation(EmptySettings, Total, fixture.library.tools), "ai", AISettings
        ),
    )
    plan = Plan.model_validate(
        {
            "name": "read",
            "sites": ["fixture"],
            "steps": [
                {
                    "id": "read",
                    "kind": "ai",
                    "implementation": "ai_read",
                    "input_schema": "empty",
                    "output_schema": "total",
                    "objective": "Read the fixture number",
                    "tools": ["read_page"],
                },
            ],
        }
    )
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "browser", PacingPolicy("fast")) as browser:
            browser.navigate('data:text/html,<div id="value">7</div>')
            context = fixture.context(plan)
            context.browsers = {"fixture": browser}
            result = fixture.pipeline.execute(
                fixture.pipeline.prepare(plan, fixture.models), context
            )
            assert result.final == Total(total=7)
            for name, model in MODELS.items():
                sdk = ProviderFixture(name)
                providers = Registry[Provider]("provider")
                providers.register(name, sdk.provider())
                context.model_service = ModelService(
                    Credentials({}), providers, settings=ModelsSettings(provider=name, model=model)
                )
                runtime = context.step(plan.steps[0], {})
                model_result = runtime.models.request(sdk.request())
                assert model_result.kind == "output", model_result.error
                assert model_result.output == {"answer": 42}
                assert browser.text("#value") == "7"
