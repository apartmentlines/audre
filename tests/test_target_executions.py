"""Verify independent target execution identities and atomic publication evidence."""

from __future__ import annotations

from typing import override

from datetime import UTC, datetime
from collections.abc import Sequence
import json

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from pydantic import BaseModel

from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import (
    CollectedRecord,
    Entity,
    Event,
    JsonObject,
    Outcome,
    TargetResolution,
)
from audre.storage.database import Database
from audre.storage.publication import PublicationContext, Publisher
from audre.storage.tables import AttemptRow, PublicationRow, FeedTrackingRow, RecordRow, EventRow
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.interfaces import StepContext
from audre.domain.retrieval import TargetCollection
from audre.plans.recovery import CrashRecovery
from audre.diagnostics.queries import DiagnosticQueries
from audre.domain.event_queries import StatusQuery
from audre.domain.queries import RecordQuery
from audre.storage.queries import RecordQueries
from audre.plans.steps import CollectedRecords, RegisteredStep
from audre.plans.tools import EmptySettings
from audre.config.credentials import Credentials
from audre.config.settings import ModelsSettings
from audre.config.runtime import RunOverrides
from audre.domain.interfaces import Provider
from audre.domain.registry import Registry
from audre.models.service import ModelService
from audre.domain.models import ModelRequest, ModelResult, ToolCall
from .test_pipeline import ScriptedProvider
from .test_runner import ControlledSite, RunnerFixture
from . import test_runner

runner = test_runner.runner


class TargetFixture:
    """Configure three targets while retaining the actual runtime and database."""

    targets: list[str] = [
        f"https://www.facebook.com/groups/{identifier}/" for identifier in (123, 456, 789)
    ]

    @classmethod
    def configure(cls, fixture: RunnerFixture) -> None:
        """Select one multi-target plan with the normal collector contracts."""
        fixture.set_profile(["collect_facebook"])
        path = fixture.setup.paths.config_dir / "plans" / "collect_facebook.toml"
        path.write_text(
            path.read_text().replace(
                '["https://www.facebook.com/groups/123/"]', json.dumps(cls.targets)
            )
        )


def test_target_publications_have_independent_identity_and_survive_audit_retention(
    database: Database,
) -> None:
    """Two targets commit independently, including empty results, without duplicate commits."""
    now = datetime.now(UTC)
    audit = AuditLifecycle(EventWriter(database, SecretRedactor()))
    run = audit.start_run("default", "/fixture", 1, "fixture", "owner", now)
    parent = audit.start_attempt(run, "collect", [], now, target_count=2)
    contexts: list[PublicationContext] = []
    for target in ("https://example.test/a", "https://example.test/b"):
        child = audit.start_attempt(
            run,
            "collect",
            [],
            now,
            parent_attempt_id=parent.id,
            target=target,
            outcome=Outcome.PENDING,
        )
        context = PublicationContext(
            run_id=run.id,
            attempt_id=child.id,
            profile=run.profile,
            plan=parent.plan,
            parent_attempt_id=parent.id,
            target=target,
        )
        Publisher(database).publish([], {}, context, now)
        contexts.append(context)
    with pytest.raises(IntegrityError):
        Publisher(database).publish([], {}, contexts[0], now)
    with database.transaction() as session:
        rows = list(session.scalars(select(AttemptRow)))
        assert len(rows) == 3
        assert sum(row.target_count for row in rows) == 2
        for row in rows:
            session.delete(row)
    with database.read() as session:
        publications = list(session.scalars(select(PublicationRow).order_by(PublicationRow.id)))
        assert [row.target for row in publications] == [context.target for context in contexts]
        assert {row.parent_attempt_id for row in publications} == {str(parent.id.value)}
        assert len({row.attempt_id for row in publications}) == 2


@pytest.mark.parametrize(
    "plans", [[], ["collect_facebook"], ["collect_reddit", "collect_facebook"]]
)
def test_selected_targets_publish_only_requested_work_in_configured_order(
    runner: RunnerFixture,
    plans: list[str],
) -> None:
    """Filters change actual browser work, publication and diagnostics without editing files."""
    TargetFixture.configure(runner)
    runner.set_profile()
    path = runner.setup.paths.config_dir / "plans" / "collect_facebook.toml"
    original = path.read_text()
    selected = [TargetFixture.targets[2], TargetFixture.targets[0], TargetFixture.targets[0]]
    result = runner.service.run("default", RunOverrides(plans=plans, targets=selected))
    assert result.run.outcome == Outcome.SUCCEEDED
    assert [item.attempt.plan for item in result.attempts] == ["collect_facebook"]
    children = result.attempts[0].targets
    assert [item.attempt.target for item in children] == [selected[1], selected[0]]
    assert runner.sites["facebook"].calls == 2 and runner.sites["reddit"].calls == 0
    assert path.read_text() == original
    with runner.database.read() as session:
        publications = list(session.scalars(select(PublicationRow)))
        assert {row.target for row in publications} == set(selected)
        for child in children:
            events = list(
                session.scalars(
                    select(EventRow).where(EventRow.attempt_id == str(child.attempt.id.value))
                )
            )
            assert events and all(
                event.details["target"] == child.attempt.target for event in events
            )
            assert any(event.operation == "step.started" for event in events)


def test_plan_selection_skips_invalid_unselected_plan(runner: RunnerFixture) -> None:
    """A broken unrelated plan cannot block a focused run."""
    path = runner.setup.paths.config_dir / "plans" / "collect_facebook.toml"
    path.write_text("invalid toml")
    result = runner.service.run("default", RunOverrides(plans=["collect_reddit"]))
    assert result.run.outcome == Outcome.SUCCEEDED
    assert runner.sites["facebook"].calls == 0


@pytest.mark.parametrize(
    "overrides",
    [
        RunOverrides(plans=["missing"]),
        RunOverrides(targets=["missing"]),
        RunOverrides(targets=["https://www.facebook.com/groups/123/", "missing"]),
        RunOverrides(plans=["collect_reddit"], targets=["https://www.facebook.com/groups/123/"]),
    ],
)
def test_invalid_selection_starts_no_work(runner: RunnerFixture, overrides: RunOverrides) -> None:
    """Every requested value must match before any attempt or publication is created."""
    with pytest.raises(ConfigurationError):
        runner.service.run("default", overrides)
    assert all(site.calls == 0 for site in runner.sites.values())
    with runner.database.read() as session:
        assert list(session.scalars(select(AttemptRow))) == []
        assert list(session.scalars(select(PublicationRow))) == []


def test_preflight_prepares_complete_independent_target_pipelines(runner: RunnerFixture) -> None:
    """Target scope is fixed before execution and literal cross-target inputs are rejected."""
    path = runner.setup.paths.config_dir / "plans" / "collect_facebook.toml"
    original = path.read_text()
    targets = '["https://www.facebook.com/groups/123/", "https://www.facebook.com/groups/456/"]'
    path.write_text(original.replace('["https://www.facebook.com/groups/123/"]', targets))
    prepared = runner.service.validate("default").plans[0]
    assert len(prepared.target_executions) == 2
    assert [item.plan.targets for item in prepared.target_executions] == [
        ["https://www.facebook.com/groups/123/"],
        ["https://www.facebook.com/groups/456/"],
    ]
    assert all(len(item.steps) == len(prepared.steps) for item in prepared.target_executions)
    path.write_text(path.read_text().replace('"$plan.targets"', targets))
    with pytest.raises(ConfigurationError, match="each target must execute independently"):
        runner.service.validate("default")


@pytest.mark.parametrize(
    "failure", ["transient", "cancel", "hard", "publication", "infrastructure"]
)
def test_completed_targets_survive_failures_and_remaining_targets_continue(
    runner: RunnerFixture,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """Retry only B; retain A, continue C except on cancellation, and isolate all checkpoints."""
    TargetFixture.configure(runner)
    collect = ControlledSite.collect
    calls: list[str] = []
    budgets: list[int] = []

    def controlled(
        site: ControlledSite,
        target: str,
        entity: Entity,
        settings: JsonObject,
        context: StepContext,
    ) -> TargetCollection:
        calls.append(target)
        result = collect(site, target, entity, settings, context)
        if target == TargetFixture.targets[1]:
            assert runner.count(PublicationRow) == 1
            assert not context.collection_attempt.receipts
            budgets.append(id(context.collection_attempt.target(result.completion.scope, 3600)))
            if failure == "cancel":
                context.cancellation.set()
                context.check()
            if failure == "infrastructure":
                raise OSError("Shared browser infrastructure failed")
            if failure != "publication":
                raise AudreError(
                    "Controlled target failure",
                    ErrorCategory.TRANSIENT if failure == "transient" else ErrorCategory.HARD,
                )
        return result

    publish_targets = Publisher.publish_targets

    def fail_publication(
        self: Publisher,
        session: Session,
        targets: Sequence[TargetResolution],
        records: Sequence[CollectedRecord],
        publication_id: int,
        verified_targets: set[tuple[str, str]],
    ) -> None:
        publish_targets(self, session, targets, records, publication_id, verified_targets)
        if failure == "publication" and calls[-1] == TargetFixture.targets[1]:
            raise AudreError("Controlled transaction failure after staging")

    monkeypatch.setattr(ControlledSite, "collect", controlled)
    monkeypatch.setattr(Publisher, "publish_targets", fail_publication)
    result = runner.service.run("default")
    targets = result.attempts[0].targets
    assert result.run.outcome == (Outcome.CANCELLED if failure == "cancel" else Outcome.FAILED)
    assert [item.attempt.outcome for item in targets] == [
        Outcome.SUCCEEDED,
        Outcome.CANCELLED if failure == "cancel" else Outcome.FAILED,
        (
            Outcome.CANCELLED
            if failure == "cancel"
            else (Outcome.FAILED if failure == "infrastructure" else Outcome.SUCCEEDED)
        ),
    ]
    assert calls.count(TargetFixture.targets[0]) == 1
    assert calls.count(TargetFixture.targets[1]) == (3 if failure == "transient" else 1)
    stopped = failure in {"cancel", "infrastructure"}
    assert calls.count(TargetFixture.targets[2]) == (0 if stopped else 1)
    assert len(set(budgets)) == 1
    assert len(set(runner.sites["facebook"].boundaries)) == 1
    committed = 1 if stopped else 2
    assert runner.count(PublicationRow) == runner.count(RecordRow) == committed
    with runner.database.read() as session:
        assert set(session.scalars(select(FeedTrackingRow.target))) == {
            TargetFixture.targets[index] for index in ([0] if stopped else [0, 2])
        }
    status = DiagnosticQueries(runner.database).status(StatusQuery(run_id=result.run.id.value))[0]
    summaries = status["attempts"]
    assert isinstance(summaries, list)
    parent = next(item for item in summaries if isinstance(item, dict) and item["target"] is None)
    assert isinstance(parent, dict)
    assert parent["publication_counts"] == result.attempts[0].publication_counts
    records = RecordQueries(runner.database).query(RecordQuery(run_id=result.run.id.value))
    assert records.total_matches == committed


@pytest.mark.parametrize("committed,created", [(0, 3), (1, 3), (3, 3), (2, 2)])
def test_crash_recovery_requires_every_planned_target(
    database: Database,
    committed: int,
    created: int,
) -> None:
    """Commits survive missing status events; missing or unfinished targets cannot imply success."""
    now = datetime.now(UTC)
    writer = EventWriter(database, SecretRedactor(), record_level="error")
    audit = AuditLifecycle(writer)
    run = audit.start_run("default", "/fixture", 1, "fixture", "owner", now)
    parent = audit.start_attempt(run, "collect", ["sample"], now, target_count=3)
    children = []
    for index in range(created):
        child = audit.start_attempt(
            run,
            "collect",
            ["sample"],
            now,
            parent_attempt_id=parent.id,
            target=f"https://example.test/{index}",
            outcome=Outcome.PENDING,
        )
        children.append(child)
        if index < committed:
            Publisher(database).publish(
                [],
                {},
                PublicationContext(
                    run_id=run.id,
                    attempt_id=child.id,
                    profile=run.profile,
                    plan=parent.plan,
                    parent_attempt_id=parent.id,
                    target=child.target,
                ),
                now,
            )
    CrashRecovery(writer).reconcile("/fixture", "fixture", now)
    with database.read() as session:
        parent_row = session.get(AttemptRow, str(parent.id.value))
        assert parent_row is not None
        assert parent_row.outcome == (Outcome.SUCCEEDED if committed == 3 else Outcome.INTERRUPTED)
        for index, child in enumerate(children):
            row = session.get(AttemptRow, str(child.id.value))
            assert row is not None
            assert row.outcome == (Outcome.SUCCEEDED if index < committed else Outcome.INTERRUPTED)
        assert len(list(session.scalars(select(PublicationRow)))) == committed


class FinalValidation:
    """Reject one target after its collector has completed every required pass."""

    input_type: type[CollectedRecords] = CollectedRecords
    output_type: type[CollectedRecords] = CollectedRecords

    def execute(self, inputs: BaseModel, context: StepContext) -> CollectedRecords:
        """Require downstream success before the target is eligible to publish."""
        if context.plan.targets == [TargetFixture.targets[1]]:
            raise AudreError("Downstream validation rejected target")
        return CollectedRecords.model_validate(inputs)


@pytest.mark.parametrize("ai", [False, True])
def test_complete_pipeline_validation_is_independent_for_python_and_ai_targets(
    runner: RunnerFixture,
    ai: bool,
) -> None:
    """A later step can reject B without losing A or preventing C's complete pipeline."""
    TargetFixture.configure(runner)
    runner.library.steps.register(
        "final_validation", RegisteredStep(FinalValidation(), retry_safe=True)
    )
    path = runner.setup.paths.config_dir / "plans" / "collect_facebook.toml"
    configuration = path.read_text()
    provider = ScriptedProvider()
    if ai:
        providers = Registry[Provider]("provider")
        providers.register("fixture", provider)
        models = ModelService(
            Credentials({}), providers, settings=ModelsSettings(provider="fixture", model="fixture")
        )
        runner.service.models = runner.service.preflight.models = models
        configuration = (
            configuration.replace('kind = "python"', 'kind = "ai"')
            .replace(
                'implementation = "facebook_collect"',
                'implementation = "ai_collect"\nobjective = "Collect the supplied target"',
            )
            .replace("tools = []", 'tools = ["facebook_collect"]')
            .replace("[steps.settings]", "[steps.settings.tool_settings.facebook_collect]")
        )
    path.write_text(configuration + """
[[steps]]
id = "validate"
kind = "python"
implementation = "final_validation"
input_schema = "collected_records"
output_schema = "collected_records"
[steps.inputs]
records = "$steps.collect.records"
targets = "$steps.collect.targets"
collections = "$steps.collect.collections"
""")
    result = runner.service.run("default")
    assert result.run.outcome == Outcome.FAILED
    assert [item.attempt.outcome for item in result.attempts[0].targets] == [
        Outcome.SUCCEEDED,
        Outcome.FAILED,
        Outcome.SUCCEEDED,
    ]
    assert runner.count(PublicationRow) == runner.count(RecordRow) == 2
    if ai:
        initial = [request for request in provider.requests if request.messages[-1].role != "tool"]
        assert len(initial) == 3
        assert all(len(request.messages) == 2 for request in initial)
        assert [
            json.loads(request.messages[-1].text)["inputs"]["targets"] for request in initial
        ] == [[target] for target in TargetFixture.targets]


class CrossTargetProvider(ScriptedProvider):
    """Attempt to collect a sibling target from inside the current target's AI pipeline."""

    @override
    def request(self, request: ModelRequest) -> ModelResult:
        """Choose a valid plan target that is outside this execution's allowed scope."""
        inputs = json.loads(request.messages[-1].text)["inputs"]
        current = inputs["targets"][0]
        sibling = next(target for target in TargetFixture.targets if target != current)
        return ModelResult(
            kind="tools",
            tool_calls=[
                ToolCall(
                    id="foreign",
                    name="facebook_collect",
                    arguments={"entity": "facebook_groups", "targets": [sibling]},
                )
            ],
        )


def test_ai_cannot_collect_a_sibling_target(runner: RunnerFixture) -> None:
    """Dynamic tool arguments cannot widen the independently validated execution scope."""
    TargetFixture.configure(runner)
    providers = Registry[Provider]("provider")
    providers.register("fixture", CrossTargetProvider())
    models = ModelService(
        Credentials({}), providers, settings=ModelsSettings(provider="fixture", model="fixture")
    )
    runner.service.models = runner.service.preflight.models = models
    path = runner.setup.paths.config_dir / "plans" / "collect_facebook.toml"
    path.write_text(
        path.read_text()
        .replace('kind = "python"', 'kind = "ai"')
        .replace(
            'implementation = "facebook_collect"',
            'implementation = "ai_collect"\nobjective = "Collect the supplied target"',
        )
        .replace("tools = []", 'tools = ["facebook_collect"]')
        .replace("[steps.settings]", "[steps.settings.tool_settings.facebook_collect]")
    )
    result = runner.service.run("default")
    assert result.run.outcome == Outcome.FAILED
    assert len(result.attempts[0].targets) == 3
    assert all(item.category == ErrorCategory.CONFIGURATION for item in result.attempts[0].targets)
    assert runner.sites["facebook"].calls == runner.count(PublicationRow) == 0


def test_target_status_hides_shared_scope_and_publication_counts(database: Database) -> None:
    """An entity grant cannot reveal a target or counts from a partially authorized execution."""
    now = datetime.now(UTC)
    writer = EventWriter(database, SecretRedactor())
    audit = AuditLifecycle(writer)
    run = audit.start_run("default", "/fixture", 1, "fixture", "owner", now)
    parent = audit.start_attempt(run, "collect", ["allowed", "hidden"], now, target_count=1)
    child = audit.start_attempt(
        run,
        "collect",
        ["allowed", "hidden"],
        now,
        parent_attempt_id=parent.id,
        target="https://example.test/private",
    )
    Publisher(database).publish(
        [],
        {},
        PublicationContext(
            run_id=run.id,
            attempt_id=child.id,
            profile=run.profile,
            plan=parent.plan,
            parent_attempt_id=parent.id,
            target=child.target,
        ),
        now,
    )
    status = DiagnosticQueries(database).status(
        StatusQuery(run_id=run.id.value),
        allowed_entities=frozenset({"allowed"}),
    )
    assert "private" not in json.dumps(status)
    attempts = status[0]["attempts"]
    assert isinstance(attempts, list)
    for item in attempts:
        assert isinstance(item, dict)
        assert item["outcome"] == "unknown"
        assert item["parent_attempt_id"] is None and item["target_count"] is None
        assert "publication_counts" not in item


class EmptyWorkflow:
    """Exercise a workflow with no source collection or target fan-out."""

    input_type: type[EmptySettings] = EmptySettings
    output_type: type[CollectedRecords] = CollectedRecords

    def __init__(self) -> None:
        self.calls: int = 0

    def execute(self, inputs: BaseModel, context: StepContext) -> CollectedRecords:
        """Run once without inventing a source target."""
        del inputs
        self.calls += 1
        assert not context.plan.targets
        return CollectedRecords()


def test_non_collection_workflow_runs_once_without_target_children(runner: RunnerFixture) -> None:
    """Target isolation applies to collection without duplicating ordinary workflows."""
    operation = EmptyWorkflow()
    runner.library.schemas.register("empty", EmptySettings)
    runner.library.steps.register("empty", RegisteredStep(operation))
    path = runner.setup.paths.config_dir / "plans" / "workflow.toml"
    path.write_text("""name = "workflow"
[[steps]]
id = "work"
kind = "python"
implementation = "empty"
input_schema = "empty"
output_schema = "collected_records"
""")
    runner.set_profile(["workflow"])
    result = runner.service.run("default")
    assert result.run.outcome == Outcome.SUCCEEDED
    assert operation.calls == 1
    assert not result.attempts[0].targets


@pytest.mark.parametrize("boundary", ["publication_event", "outcome_event", "cancellation"])
def test_post_commit_reporting_failure_retains_success_and_counts(
    runner: RunnerFixture,
    monkeypatch: pytest.MonkeyPatch,
    boundary: str,
) -> None:
    """A committed B is successful even if its terminal reporting fails; C must not start."""
    TargetFixture.configure(runner)
    emit = EventWriter.emit
    transition = AuditLifecycle.transition

    def failing_emit(writer: EventWriter, event: Event) -> None:
        if event.operation == "publication.completed" and runner.count(PublicationRow) == 2:
            if boundary == "publication_event":
                raise OSError("Diagnostic event failed after commit")
            if boundary == "cancellation":
                raise KeyboardInterrupt
        emit(writer, event)

    def failing_transition(audit: AuditLifecycle, event: Event) -> None:
        if (
            boundary == "outcome_event"
            and event.operation == "attempt.completed"
            and event.details.get("publication_id") == 2
        ):
            raise OSError("Terminal audit failed after commit")
        transition(audit, event)

    monkeypatch.setattr(EventWriter, "emit", failing_emit)
    monkeypatch.setattr(AuditLifecycle, "transition", failing_transition)
    result = runner.service.run("default")
    interrupted = Outcome.CANCELLED if boundary == "cancellation" else Outcome.FAILED
    assert result.run.outcome == interrupted
    assert [item.attempt.outcome for item in result.attempts[0].targets] == [
        Outcome.SUCCEEDED,
        Outcome.SUCCEEDED,
        interrupted,
    ]
    assert runner.sites["facebook"].calls == runner.count(PublicationRow) == 2
    assert result.attempts[0].publication_counts["publications"] == 2
    assert result.attempts[0].publication_counts["inserted"] == 2
    with runner.database.read() as session:
        for item in result.attempts[0].targets:
            stored = session.get(AttemptRow, str(item.attempt.id.value))
            assert stored is not None and stored.outcome == item.attempt.outcome
