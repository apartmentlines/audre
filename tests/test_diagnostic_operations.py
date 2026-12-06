"""Verify local exports and retention preserve live work, private material and published provenance."""

from __future__ import annotations

import json
import socket
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, func

from audre.diagnostics.service import DiagnosticService
from audre.diagnostics.cleanup import CleanupCounts, CleanupRequest
from audre.domain.contracts import Event, Outcome
from audre.domain.errors import AudreError
from audre.domain.event_queries import StatusQuery
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.tables import ArtifactRow, EventRow, PublicationRow, RecordRow, RunRow
from .test_runner import RunnerFixture


@pytest.fixture
def diagnostics() -> Iterator[tuple[RunnerFixture, DiagnosticService]]:
    fixture = RunnerFixture()
    try:
        yield fixture, DiagnosticService(fixture.setup, fixture.writer)
    finally:
        fixture.database.close()


def test_private_export_contains_run_logs_versions_and_explicit_evidence_availability(
    diagnostics: tuple[RunnerFixture, DiagnosticService],
) -> None:
    fixture, service = diagnostics
    result = fixture.service.run("default")
    run_id = result.run.id
    fixture.setup.settings.diagnostics.snapshots = True
    now = datetime.now(UTC)
    available = service.artifacts.write_text(
        "snapshot", "Useful evidence password=hidden-password", now, run_id=run_id
    )
    missing = service.artifacts.write_text("snapshot", "Missing evidence", now, run_id=run_id)
    expired = service.artifacts.write_text(
        "snapshot", "Expired evidence", now - timedelta(days=9), run_id=run_id
    )
    with fixture.database.read() as session:
        row = session.get(ArtifactRow, str(missing.id))
        assert row is not None
        service.artifacts.path(row.relative_path).unlink()
    with fixture.database.transaction() as session:
        row = session.get(ArtifactRow, str(expired.id))
        assert row is not None
        service.artifacts.path(row.relative_path).unlink()
        row.availability = "expired"
    first = service.export(run_id.value)
    second = service.export(run_id.value)
    assert first.stat().st_mode & 0o777 == 0o600
    with zipfile.ZipFile(second) as bundle:
        assert {
            "README.txt",
            "summary.json",
            "events.jsonl",
            "runtime.json",
            "evidence.json",
        } <= set(bundle.namelist())
        summary = json.loads(bundle.read("summary.json"))
        assert summary["outcome"] == "succeeded" and summary["attempt_count"] == 4
        events = [json.loads(line) for line in bundle.read("events.jsonl").splitlines()]
        assert any(event["operation"] == "run.configuration" for event in events)
        versions = json.loads(bundle.read("runtime.json"))["dependencies"]
        assert versions["audre"] and versions["camoufox"]
        evidence = {
            item["id"]: item for item in json.loads(bundle.read("evidence.json"))["artifacts"]
        }
        assert evidence[str(available.id)]["included"]
        assert evidence[str(missing.id)]["availability"] == "unavailable"
        assert evidence[str(expired.id)]["availability"] == "expired"
        assert sum(name.startswith("evidence/") for name in bundle.namelist()) == 1
        content = bundle.read(evidence[str(available.id)]["path"]).decode()
        assert "Useful evidence" in content and "hidden-password" not in content
        assert all(not name.endswith(".zip") for name in bundle.namelist())


def test_unavailable_page_capture_preserves_collection_outcome(
    diagnostics: tuple[RunnerFixture, DiagnosticService],
) -> None:
    """A source without passive capture markers still publishes and reports missing evidence."""
    fixture, service = diagnostics
    fixture.setup.settings.diagnostics.snapshots = True
    fixture.setup.settings.diagnostics.screenshots = True
    fixture.setup.settings.diagnostics.traces = True
    result = fixture.service.run("default")
    assert result.run.outcome == Outcome.SUCCEEDED
    assert fixture.count(RecordRow) == 2
    events = [event for event in fixture.events() if event.operation == "browser.evidence"]
    assert len(events) == 2
    assert all(event.severity == "warning" and event.details["unavailable"] for event in events)
    with zipfile.ZipFile(service.export(result.run.id.value)) as bundle:
        evidence = json.loads(bundle.read("evidence.json"))["artifacts"]
        assert len(evidence) == 2
        assert all(item["kind"] == "trace" and item["included"] for item in evidence)


def test_retention_protects_live_runs_active_evidence_and_permanent_publications(
    diagnostics: tuple[RunnerFixture, DiagnosticService],
) -> None:
    fixture, service = diagnostics
    completed = fixture.service.run("default")
    fixture.service.run("default")
    now = datetime.now(UTC)
    old = now - timedelta(days=40)
    fixture.setup.settings.diagnostics.snapshots = True
    expired = service.artifacts.write_text("snapshot", "Old evidence", old, run_id=completed.run.id)
    active = service.artifacts.write_text("snapshot", "Active evidence", old)
    profile_path = fixture.setup.paths.config_dir / "profiles" / "default.toml"
    audit = fixture.service.audit
    live = audit.start_run(
        "default", str(profile_path.resolve()), 1, socket.gethostname(), str(uuid4()), old
    )
    live_artifact = service.artifacts.write_text("snapshot", "Live evidence", old, run_id=live.id)
    with fixture.database.transaction() as session:
        for row in session.scalars(
            select(EventRow).where(EventRow.run_id == str(completed.run.id.value))
        ):
            row.occurred_at = old
        run = session.get(RunRow, str(completed.run.id.value))
        assert run is not None
        run.started_at, run.finished_at = old, old
        row = session.get(ArtifactRow, str(active.id))
        assert row is not None
        row.active = True
    with Ownership(fixture.database).profile(profile_path):
        with pytest.raises(OwnershipUnavailable):
            service.cleanup.execute(CleanupRequest(), lambda _: True, now=now)
        assert service.artifacts.reference(expired.id).availability == "available"
        assert service.artifacts.reference(active.id).availability == "available"
        assert service.artifacts.reference(live_artifact.id).availability == "available"
        assert (
            service.queries.status(StatusQuery(run_id=live.id.value))[0]["outcome"]
            == Outcome.RUNNING
        )
    service.reconcile()
    assert (
        service.queries.status(StatusQuery(run_id=live.id.value))[0]["outcome"]
        == Outcome.INTERRUPTED
    )
    removed = service.cleanup.execute(CleanupRequest(), lambda _: True, now=now)
    assert removed is not None
    assert (
        removed.counts.events > 0
        and removed.counts.runs == 1
        and removed.counts.artifact_files == 1
    )
    with fixture.database.read() as session:
        assert session.get(ArtifactRow, str(expired.id)) is None
    with fixture.database.read() as session:
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 4
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 2
    assert all(
        path.exists()
        for path in (fixture.setup.paths.config_dir, fixture.setup.paths.state_dir / "browsers")
    )


def test_retention_switches_and_path_escape_protection(
    diagnostics: tuple[RunnerFixture, DiagnosticService],
) -> None:
    fixture, service = diagnostics
    now = datetime.now(UTC)
    old = now - timedelta(days=40)
    settings = fixture.setup.settings.diagnostics
    settings.snapshots, settings.delete_artifacts, settings.delete_events = True, False, False
    artifact = service.artifacts.write_text("snapshot", "Retained", old)
    fixture.writer.emit(
        Event(occurred_at=old, severity="warning", operation="fixture", message="Retained warning")
    )
    retained = service.cleanup.execute(CleanupRequest(), lambda _: True, now=now)
    assert retained is not None and retained.counts == CleanupCounts()
    settings.delete_events = True
    removed = service.cleanup.execute(CleanupRequest(), lambda _: True, now=now)
    assert removed is not None and removed.counts.events == 1
    assert service.artifacts.reference(artifact.id).availability == "available"
    outside = fixture.setup.paths.state_dir / "protected.txt"
    outside.write_text("preserve me")
    with fixture.database.transaction() as session:
        row = session.get(ArtifactRow, str(artifact.id))
        assert row is not None
        row.relative_path = "../../protected.txt"
    settings.delete_artifacts = True
    with pytest.raises(AudreError, match="escapes"):
        service.cleanup.execute(CleanupRequest(), lambda _: True, now=now)
    assert outside.read_text() == "preserve me"
