"""Verify coupled collection receipts, atomic failures, and trusted model-tool publication."""

from __future__ import annotations

from typing import override

from collections.abc import Sequence
from datetime import datetime

import pytest
from playwright.sync_api import TimeoutError as BrowserTimeout
from sqlalchemy.orm import Session

from audre.config.credentials import Credentials
from audre.config.settings import ModelsSettings
from audre.domain.contracts import Entity, JsonObject, Outcome
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.interfaces import BrowserOperations, Provider, StepContext
from audre.domain.models import ModelRequest, ModelResult, ToolCall
from audre.domain.registry import Registry
from audre.domain.retrieval import CollectionCompletion, TargetCollection
from audre.models.service import ModelService
from audre.plans.steps import CollectedRecords
from audre.sites.traversal import CollectionAttempt
from audre.sites.retrieval import TargetReadContext
from audre.storage.tables import (
    FeedTrackingRow,
    PublicationRow,
    RecordRow,
    TargetResolutionRow,
    TargetRow,
    TargetMetricRow,
)
from audre.storage.tracking import CollectionTracking
from .test_pipeline import ScriptedProvider
from .test_runner import ControlledSite, MemoryBrowser, RunnerFixture
from . import test_runner

runner = test_runner.runner


class CollectionProvider(ScriptedProvider):
    """Exercise actual registered tools while controlling only the model's final output."""

    def __init__(self, behavior: str) -> None:
        super().__init__()
        self.behavior: str = behavior

    @override
    def request(self, request: ModelRequest) -> ModelResult:
        """Return source tool results intact, corrupted, omitted, or without calling the tool."""
        if self.behavior == "skip":
            return ModelResult(kind="output", output=CollectedRecords().model_dump(mode="json"))
        if request.messages[-1].role == "tool":
            result = CollectedRecords.model_validate(request.messages[-1].tool_results[0].value)
            if self.behavior == "alter":
                result.records[0].payload["content"] = "Invented model content"
            elif self.behavior == "omit":
                result.records.clear()
            elif self.behavior == "evidence":
                result.collections.clear()
            elif self.behavior == "metadata":
                result.collections[0].metadata.member_count = 999
            elif self.behavior == "repeat" and len(self.requests) == 1:
                self.requests.append(request)
                return ModelResult(
                    kind="tools",
                    tool_calls=[
                        ToolCall(
                            id="repeat",
                            name="facebook_collect",
                            arguments={
                                "entity": "facebook_groups",
                                "targets": ["https://www.facebook.com/groups/123/"],
                            },
                        )
                    ],
                )
            return ModelResult(kind="output", output=result.model_dump(mode="json"))
        return super().request(request)


@pytest.mark.parametrize(
    "behavior", ["intact", "repeat", "alter", "omit", "evidence", "metadata", "skip"]
)
def test_model_collection_requires_actual_unchanged_source_results(
    runner: RunnerFixture, behavior: str
) -> None:
    """Models may orchestrate collection but cannot fabricate its success or rewrite observations."""
    runner.set_profile(["collect_facebook"])
    providers = Registry[Provider]("provider")
    providers.register("fixture", CollectionProvider(behavior))
    models = ModelService(
        Credentials({}), providers, settings=ModelsSettings(provider="fixture", model="fixture")
    )
    runner.service.models = runner.service.preflight.models = models
    path = runner.setup.paths.config_dir / "plans" / "collect_facebook.toml"
    path.write_text("""name = "collect_facebook"
sites = ["facebook"]
entities = ["facebook_groups"]
targets = ["https://www.facebook.com/groups/123/"]
[[steps]]
id = "collect"
kind = "ai"
implementation = "ai_collect"
input_schema = "collection_request"
output_schema = "collected_records"
objective = "Collect both required Facebook passes using the supplied tool."
tools = ["facebook_collect"]
[steps.inputs]
entity = "facebook_groups"
targets = "$plan.targets"
[steps.settings.tool_settings.facebook_collect]
recent_activity_posts = 4
""")
    result = runner.service.run("default")
    succeeds = behavior in {"intact", "repeat"}
    assert result.run.outcome == (Outcome.SUCCEEDED if succeeds else Outcome.FAILED), result
    assert runner.sites["facebook"].calls == (0 if behavior == "skip" else 1)
    assert runner.count(RecordRow) == runner.count(PublicationRow) == int(succeeds)
    assert runner.count(FeedTrackingRow) == int(succeeds)
    assert runner.count(TargetRow) == runner.count(TargetMetricRow) == int(succeeds)


def test_later_target_failure_retains_earlier_target_and_checkpoints(
    runner: RunnerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A target's committed records and checkpoints survive another target's failed pass."""
    runner.set_profile(["collect_facebook"])
    path = runner.setup.paths.config_dir / "plans" / "collect_facebook.toml"
    path.write_text(
        path.read_text().replace(
            'targets = ["https://www.facebook.com/groups/123/"]',
            'targets = ["https://www.facebook.com/groups/123/", "https://www.facebook.com/groups/456/"]',
        )
    )
    collect = ControlledSite.collect

    def fail_second(
        site: ControlledSite,
        target: str,
        entity: Entity,
        settings: JsonObject,
        context: StepContext,
    ) -> TargetCollection:
        if target.endswith("/456/"):
            assert not context.collection_attempt.receipts
            raise AudreError("Required Recent Activity feed is unavailable")
        return collect(site, target, entity, settings, context)

    monkeypatch.setattr(ControlledSite, "collect", fail_second)
    result = runner.service.run("default")
    assert result.run.outcome == Outcome.FAILED
    assert all(
        runner.count(table) == 1
        for table in (
            RecordRow,
            PublicationRow,
            TargetResolutionRow,
            FeedTrackingRow,
            TargetRow,
            TargetMetricRow,
        )
    )


def test_publication_failure_rolls_back_records_aliases_and_tracking(
    runner: RunnerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even failure after checkpoint flush leaves no independently committed collection state."""
    runner.set_profile(["collect_facebook"])
    reconcile = CollectionTracking.reconcile

    def fail_after_tracking(
        tracking: CollectionTracking,
        session: Session,
        completions: Sequence[CollectionCompletion],
        publication_id: int,
    ) -> None:
        reconcile(tracking, session, completions, publication_id)
        session.flush()
        assert session.get(PublicationRow, publication_id) is not None
        raise AudreError("Controlled publication transaction failure")

    monkeypatch.setattr(CollectionTracking, "reconcile", fail_after_tracking)
    assert runner.service.run("default").run.outcome == Outcome.FAILED
    assert all(
        runner.count(table) == 0
        for table in (
            RecordRow,
            PublicationRow,
            TargetResolutionRow,
            FeedTrackingRow,
            TargetRow,
            TargetMetricRow,
        )
    )
    monkeypatch.setattr(CollectionTracking, "reconcile", reconcile)
    assert runner.service.run("default").run.outcome == Outcome.SUCCEEDED
    assert runner.count(RecordRow) == runner.count(FeedTrackingRow) == 1


def test_incompatible_source_identity_fails_before_browser_launch(runner: RunnerFixture) -> None:
    """Missing ancestors cannot be referenced using fields that depend on nesting depth."""
    path = runner.setup.paths.config_dir / "entities" / "facebook_groups.toml"
    path.write_text(
        path.read_text().replace('fields = ["node_type", "id"]', 'fields = ["kind", "id"]')
    )
    with pytest.raises(ConfigurationError, match="unavailable ancestor fields"):
        runner.service.run("default")
    assert all(site.calls == 0 for site in runner.sites.values())
    assert runner.events() == []


def test_manual_login_excludes_handoff_but_charges_automatic_checks(
    runner: RunnerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Automatic checks and credential attempts are charged; the explicit human handoff is not."""
    runner.set_profile(["collect_facebook"])
    runner.sites["facebook"].mode = "auth"
    runner.service.credentials = Credentials(
        {"AUDRE_FACEBOOK_USERNAME": "fixture", "AUDRE_FACEBOOK_PASSWORD": "fixture"}
    )
    clock = [0.0]
    attempts: list[CollectionAttempt] = []

    def attempt(instant: datetime) -> CollectionAttempt:
        value = CollectionAttempt(instant, lambda: clock[0])
        attempts.append(value)
        return value

    authenticated = ControlledSite.authenticated

    def checked(site: ControlledSite, browser: BrowserOperations) -> bool:
        assert all(deadline.pause_started is None for deadline in attempts[-1].deadlines.values())
        clock[0] += 2
        return authenticated(site, browser)

    def login(
        site: ControlledSite, browser: BrowserOperations, credentials: dict[str, str]
    ) -> bool:
        del browser, credentials, site
        clock[0] += 3
        return False

    def manual(browser: MemoryBrowser, url: str) -> None:
        del url
        assert all(
            deadline.pause_started is not None for deadline in attempts[-1].deadlines.values()
        )
        clock[0] += 100
        browser.recovered = True

    monkeypatch.setattr("audre.plans.runner.CollectionAttempt", attempt)
    monkeypatch.setattr(ControlledSite, "authenticated", checked)
    monkeypatch.setattr(ControlledSite, "login", login)
    monkeypatch.setattr(MemoryBrowser, "manual_login", manual)
    assert runner.service.run("default", interactive=True).run.outcome == Outcome.SUCCEEDED
    deadline = next(iter(attempts[-1].deadlines.values()))
    assert deadline.excluded == 100 and deadline.elapsed == 11
    assert len(set(runner.sites["facebook"].boundaries)) == 1


def test_browser_timeout_relaunches_before_safe_replay_without_resetting_coverage(
    runner: RunnerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stalled page gets a fresh browser while the same attempt retains its charged budget."""
    runner.set_profile(["collect_reddit"])
    collect = ControlledSite.collect
    launches: list[bool] = []

    def stalled(
        site: ControlledSite,
        target: str,
        entity: Entity,
        settings: JsonObject,
        context: StepContext,
    ) -> TargetCollection:
        result = collect(site, target, entity, settings, context)
        if site.calls == 1:
            error = BrowserTimeout("Controlled private source content must not reach diagnostics")
            read = TargetReadContext.for_step(entity, site.name, context)
            deadline = context.collection_attempt.target(result.completion.scope, 3600)
            read.failed(result.completion.scope, "comments", deadline, error)
            raise error
        assert launches == [True]
        return result

    def relaunch(browser: MemoryBrowser, *, headless: bool) -> None:
        browser.worker.check_owner()
        launches.append(headless)

    monkeypatch.setattr(ControlledSite, "collect", stalled)
    monkeypatch.setattr(MemoryBrowser, "relaunch", relaunch)
    result = runner.service.run("default")
    assert result.run.outcome == Outcome.SUCCEEDED
    site = runner.sites["reddit"]
    assert site.calls == 2 and len(set(site.boundaries)) == len(set(site.budgets)) == 1
    assert site.windows[0] == site.windows[1]
    assert runner.count(PublicationRow) == 1 and runner.count(FeedTrackingRow) == 2
    failure = next(event for event in runner.events() if event.operation == "collection.incomplete")
    assert failure.severity == "warning" and failure.category == "transient"
    assert (
        failure.details["pass"] == "comments"
        and failure.details["commit_outcome"] == "not_published"
    )
    assert "private source content" not in str(
        [(event.message, event.details) for event in runner.events()]
    )
