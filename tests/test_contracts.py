"""Verify shared identities, failure semantics and explicit extension registries."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from audre.domain.contracts import (
    AttemptId,
    CollectedRecord,
    Event,
    ModelSelection,
    Outcome,
    PlanAttempt,
    Profile,
    RunId,
    StepDefinition,
)
from audre.domain.errors import AuthenticationRequired, ConfigurationError, ErrorCategory
from audre.domain.models import ModelMessage, ModelRequest, ModelResult, ToolCall
from audre.domain.registry import Registry


def test_registry_rejects_ambiguity_and_unknowns() -> None:
    """An extension is explicit, typed and independent of other registrations."""
    registry = Registry[object]("site")
    first, second = object(), object()
    registry.register("first", first)
    registry.register("second", second)
    assert registry.resolve("first") is first
    assert registry.resolve("second") is second
    assert registry.names() == ("first", "second")
    with pytest.raises(ConfigurationError, match="Duplicate"):
        registry.register("first", second)
    with pytest.raises(ConfigurationError, match="Unknown"):
        registry.resolve("missing")
    with pytest.raises(ConfigurationError, match="Invalid"):
        registry.register("../escape", first)


def test_run_and_attempt_ids_cannot_be_interchanged() -> None:
    """The typed run/attempt boundary catches incorrect correlation."""
    run_id = RunId(value=uuid4())
    attempt_id = AttemptId(value=uuid4())
    with pytest.raises(ValidationError):
        PlanAttempt.model_validate(
            dict(
                id=run_id,
                run_id=attempt_id,
                plan="collect",
                entities=[],
                started_at=datetime.now(UTC),
            )
        )


def test_authentication_warning_is_not_failure() -> None:
    """A login interruption cannot silently inflate error counts."""
    assert AuthenticationRequired("Login needed").category == ErrorCategory.AUTHENTICATION
    assert not Outcome.AWAITING_LOGIN.terminal
    assert not Outcome.RETRYING.terminal
    assert Outcome.DEFERRED.terminal
    event = Event(
        occurred_at=datetime.now(UTC),
        severity="warning",
        operation="login",
        message="Login needed",
        category=ErrorCategory.AUTHENTICATION,
        outcome=Outcome.AWAITING_LOGIN,
    )
    with pytest.raises(ValidationError, match="warning severity"):
        Event.model_validate(event.model_dump() | {"severity": "error"})
    with pytest.raises(ValidationError, match="run_id"):
        Event.model_validate(event.model_dump() | {"attempt_id": AttemptId(value=uuid4())})


@pytest.mark.parametrize("name", ["../default", "/tmp/default", "default.toml", "a/b", ""])
def test_logical_names_reject_paths(name: str) -> None:
    """Filesystem paths cannot masquerade as configuration identities."""
    with pytest.raises(ValidationError):
        Profile(name=name, plans=[])


def test_profile_defaults_and_duplicates() -> None:
    """Visibility, pacing and concurrency remain independent defaults."""
    profile = Profile(name="default", plans=["collect"])
    assert profile.headless and profile.pacing == "human"
    assert profile.execution_mode == "sequential"
    with pytest.raises(ValidationError):
        Profile(name="default", plans=["collect", "collect"])


def test_selection_and_ai_objective() -> None:
    """Per-field model inheritance is available to both step kinds."""
    defaults = ModelSelection(provider="openai", model="example")
    for kind in ("python", "ai"):
        step = StepDefinition.model_validate(
            dict(
                id="extract",
                kind=kind,
                implementation="extract",
                input_schema="page",
                output_schema="records",
                objective="Extract content" if kind == "ai" else None,
                model="override",
            )
        )
        assert step.inherit(defaults) == ModelSelection(provider="openai", model="override")
    with pytest.raises(ValidationError, match="objective"):
        StepDefinition(id="x", kind="ai", implementation="x", input_schema="x", output_schema="x")


def test_record_preserves_omission_and_unknown_source_time() -> None:
    """Observed nulls survive while uncollected fields are never synthesized."""
    record = CollectedRecord(
        entity="discussions",
        source_identity="1",
        target="example",
        retrieved_at=datetime.now(UTC),
        payload={"content": None},
    )
    assert record.payload == {"content": None}
    assert record.source_posted_at is None
    with pytest.raises(ValidationError, match="own parent"):
        CollectedRecord.model_validate(record.model_dump() | {"source_parent_identity": "1"})
    with pytest.raises(ValidationError):
        CollectedRecord.model_validate(record.model_dump() | {"retrieved_at": datetime(2026, 1, 1)})


def test_model_result_variants_and_requests() -> None:
    """Provider adapters cannot report a failure as a successful empty result."""
    call = ToolCall(id="1", name="read", arguments={})
    assert ModelResult(kind="tools", tool_calls=[call]).tool_calls == [call]
    for values in (
        {"kind": "tools"},
        {"kind": "output", "tool_calls": [call]},
        {"kind": "error"},
        {"kind": "tools", "tool_calls": [call, call]},
    ):
        with pytest.raises(ValidationError):
            ModelResult.model_validate(values)
    with pytest.raises(ValidationError, match="provider and model"):
        ModelRequest(selection=ModelSelection(), messages=[ModelMessage(role="user", text="x")])
    with pytest.raises(ValidationError, match="assistant"):
        ModelMessage(role="user", tool_calls=[call])
