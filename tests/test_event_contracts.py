"""Verify shared event selection and context before connecting storage or transports."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import logging
from uuid import uuid4

import pytest
from pydantic import ValidationError

from audre.config.settings import DiagnosticsSettings
from audre.diagnostics.context import BoundEvents, EventContext
from audre.domain.contracts import Event, RunId
from audre.domain.errors import AudreError
from audre.domain.event_queries import EventPosition, EventQuery, LocalEventQuery, StatusQuery
from audre.domain.severity import Severity


class EventCollector:
    """Collect synthetic events without invoking database or logging services."""

    def __init__(self) -> None:
        self.events: list[Event] = []

    def emit(self, event: Event) -> None:
        """Retain an emitted event for assertions."""
        self.events.append(event)


def test_severity_normalization_and_thresholds() -> None:
    """Recording includes errors at INFO and normalizes library severities."""
    assert DiagnosticsSettings().record_level == "debug"
    assert DiagnosticsSettings.model_validate({"record_level": "WARN"}).record_level == "warning"
    assert Severity.INFO.includes("error")
    assert not Severity.WARNING.includes("info")
    assert Severity.from_logging(logging.CRITICAL) == Severity.ERROR
    assert Severity.from_logging(logging.DEBUG) == Severity.DEBUG
    with pytest.raises(ValidationError):
        DiagnosticsSettings.model_validate({"record_level": "trace"})


def test_event_filters_have_stable_identity_and_strict_selection() -> None:
    """Equivalent times/arrays bind identically while control flags do not change filters."""
    first = EventQuery.model_validate(
        {"entities": ["beta", "alpha", "beta"], "since": "2026-11-29T10:00:00-05:00"}
    )
    second = EventQuery.model_validate(
        {"entities": ["alpha", "beta"], "since": "2026-11-29T15:00:00Z", "page_size": 1}
    )
    assert first.filters() == second.filters()
    assert first.initial_tail == "all"
    assert EventQuery().initial_tail == 50
    assert EventQuery(tail=0).initial_tail == 0
    assert LocalEventQuery(follow=True, after_event_id=0).filters() == EventQuery().filters()
    for value in (
        {"tail": -1},
        {"tail": True},
        {"tail": 1, "resume": "position"},
        {"cursor": "page", "resume": "position"},
        {"page_size": 501},
        {"since": "2026-11-29T10:00:00"},
        {"categories": ["not_a_category"]},
        {"outcomes": ["unknown"]},
    ):
        with pytest.raises(ValidationError):
            EventQuery.model_validate(value)


def test_remote_queries_cannot_enable_waiting_or_local_positions() -> None:
    """MCP contracts remain bounded and status rejects event-only controls."""
    for value in ({"follow": True}, {"wait": 10}, {"after_event_id": 1}):
        with pytest.raises(ValidationError):
            EventQuery.model_validate(value)
    for value in ({"severity": "warning"}, {"tail": 1}, {"operations": ["step.started"]}):
        with pytest.raises(ValidationError):
            StatusQuery.model_validate(value)
    for value in (
        {"follow": True, "cursor": "page"},
        {"follow": True, "until": "2026-11-29T10:00:00Z"},
        {"tail": 0, "after_event_id": 0},
    ):
        with pytest.raises(ValidationError):
            LocalEventQuery.model_validate(value)


def test_position_requires_correct_snapshot_or_stream_boundary() -> None:
    """Snapshot positions cannot skip beyond their horizon or constrain future resumes."""
    common = {"generation": str(uuid4()), "fingerprint": "query", "last": 5}
    for value in (
        {"kind": "snapshot"},
        {"kind": "snapshot", "horizon": 4},
        {"kind": "stream", "horizon": 6},
    ):
        with pytest.raises(ValidationError):
            EventPosition.model_validate(common | value)
    assert EventPosition.model_validate(common | {"kind": "stream"}).last == 5


def test_context_is_explicit_immutable_and_parallel_safe() -> None:
    """Workers retain their own identity and reject foreign run/entity correlation."""
    collector = EventCollector()
    parent = EventContext(run_id=RunId(value=uuid4()), profile="default")
    event = Event(occurred_at=datetime.now(UTC), severity="info", operation="test", message="test")
    contexts = [parent.bind(plan=name, entities=(name,)) for name in ("first", "second")]
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [
            workers.submit(BoundEvents(collector, context).emit, event) for context in contexts
        ]
        for future in futures:
            future.result()
    assert {(item.plan, tuple(item.entities)) for item in collector.events} == {
        ("first", ("first",)),
        ("second", ("second",)),
    }
    assert parent.plan is None and parent.entities == ()
    with pytest.raises(AudreError, match="run_id"):
        contexts[0].apply(event.model_copy(update={"run_id": RunId(value=uuid4())}))
    with pytest.raises(AudreError, match="undeclared"):
        contexts[0].apply(event.model_copy(update={"entities": ["second"]}))
    with pytest.raises(AudreError, match="replace"):
        contexts[0].bind(plan="second")
