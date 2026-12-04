"""Verify meaningful operational progress, safe metadata and truthful commit boundaries."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from audre.diagnostics.logging import EventLogging
from audre.diagnostics.progress import CollectionProgress
from audre.diagnostics.reader import EventReader
from audre.domain.contracts import Event, Outcome
from audre.domain.errors import AudreError
from audre.domain.event_queries import EventQuery
from audre.domain.retrieval import CollectionScope
from .test_pipeline import PipelineFixture
from .test_runner import RunnerFixture


class ProgressFixture:
    """Advance a monotonic clock explicitly instead of sleeping through throttling tests."""

    def __init__(self) -> None:
        self.time: float = 0.0
        self.events: list[Event] = []

    def clock(self) -> float:
        return self.time

    def emit(self, event: Event) -> None:
        self.events.append(event)


def test_collection_progress_changed_counts_throttling_and_unconditional_final() -> None:
    fixture = ProgressFixture()
    progress = CollectionProgress(
        fixture.emit,
        CollectionScope(entity="sample", site="reddit", target="https://www.reddit.com/r/sample/"),
        clock=fixture.clock,
    )
    progress.start("posts")
    for count in range(30):
        fixture.time += 0.1
        progress.observe({"records": count})
    assert all(event.severity == "debug" for event in fixture.events)
    fixture.time = 5
    progress.observe({"records": 30})
    fixture.time = 5.1
    progress.observe({"records": 31})
    progress.observe({"records": 31}, final=True)
    info = [event for event in fixture.events if event.severity == "info"]
    assert [event.details["records"] for event in info] == [30, 31]
    assert info[-1].details["final"] is True
    progress.start("comments")
    progress.observe({"records": 31}, final=True)
    assert fixture.events[-1].details["pass"] == "comments"
    assert fixture.events[-1].occurred_at <= datetime.now(UTC)


def test_model_and_step_lifecycle_have_timings_without_payloads(tmp_path: Path) -> None:
    fixture = PipelineFixture(tmp_path)
    plan = fixture.plan([123456789], ai=True)
    fixture.pipeline.execute(fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan))
    operations = [event.operation for event in fixture.events]
    assert operations.count("model.started") == operations.count("model.completed") == 2
    assert "model.selection" in operations and "step.completed" in operations
    assert all(event.run_id and event.attempt_id and event.step for event in fixture.events)
    for event in fixture.events:
        assert "123456789" not in event.model_dump_json()
        if event.operation in {"model.completed", "step.completed"}:
            assert float(str(event.details["duration_seconds"])) >= 0
    fixture.events.clear()
    fixture.provider.mode = "failure"
    with pytest.raises(AudreError):
        fixture.pipeline.execute(
            fixture.pipeline.prepare(plan, fixture.models), fixture.context(plan)
        )
    failure = next(event for event in fixture.events if event.operation == "model.completed")
    assert failure.severity == "error" and failure.category is not None


def test_publication_progress_reports_commit_only_after_success() -> None:
    fixture = RunnerFixture()
    try:
        with EventLogging.bind(fixture.writer):
            result = fixture.service.run("default")
        assert result.run.outcome == Outcome.SUCCEEDED
        events = (
            EventReader(fixture.database)
            .events(
                EventQuery(run_id=result.run.id.value, tail="all", severity="debug", page_size=500)
            )
            .events
        )
        operations = [event["operation"] for event in events]
        assert (
            operations.count("publication.started")
            == operations.count("publication.completed")
            == 2
        )
        assert (
            operations.index("publication.validation")
            < operations.index("publication.started")
            < operations.index("publication.completed")
        )
        for event in events:
            if event["operation"] == "publication.completed":
                assert isinstance(event["details"], dict) and event["details"]["inserted"] == 1
        fixture.sites["reddit"].mode = "hard"
        with EventLogging.bind(fixture.writer):
            failed = fixture.service.run("default")
        failures = (
            EventReader(fixture.database)
            .events(
                EventQuery(
                    run_id=failed.run.id.value,
                    plans=["collect_reddit"],
                    tail="all",
                    severity="debug",
                    page_size=500,
                )
            )
            .events
        )
        assert not any(event["operation"] == "publication.completed" for event in failures)
    finally:
        fixture.database.close()
