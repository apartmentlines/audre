"""Exercise diagnostic retention boundaries, read-only previews, and process exclusion."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from collections.abc import Generator, Iterable
from contextlib import contextmanager
import sqlite3
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, func, select
from sqlalchemy.orm import Session

from audre.config.settings import DiagnosticsSettings
from audre.config.loader import ConfigurationLoader
from audre.diagnostics.artifacts import ArtifactStore
from audre.diagnostics.cleanup import CleanupPreview, CleanupRequest, DiagnosticCleanup
from audre.diagnostics.compaction import CompactionResult, SQLiteCompaction
from audre.diagnostics.reader import EventReader
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.stream import EventStream
from audre.domain.contracts import RunId
from audre.domain.errors import ConfigurationError
from audre.domain.event_queries import LocalEventQuery
from audre.storage.database import Database
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.tables import ArtifactRow, AttemptRow, EventRow, RunRow
from .test_publication import Worker
from .test_runner import MemoryWorker, RunnerFixture


class CleanupFixture:
    """Seed small audit histories without website collection or notification services."""

    def __init__(self, database: Database, directory: Path) -> None:
        self.database: Database = database
        self.now: datetime = datetime.now(UTC)
        self.settings: DiagnosticsSettings = DiagnosticsSettings(snapshots=True)
        self.configuration: ConfigurationLoader = ConfigurationLoader(directory / "config")
        self.artifacts: ArtifactStore = ArtifactStore(
            directory, database, self.settings, SecretRedactor()
        )
        self.cleanup: DiagnosticCleanup = DiagnosticCleanup(
            database, self.settings, self.artifacts, self.configuration
        )

    def run(
        self, days: int, *, profile: str = "default", duration: int = 1, events: int = 1
    ) -> UUID:
        """Create a completed run with evidence at its start and one terminal attempt."""
        identifier = uuid4()
        profile_path = self.configuration.path("profiles", profile)
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        profile_path.write_text(f'name = "{profile}"\n')
        finished = self.now - timedelta(days=days)
        started = finished - timedelta(days=duration)
        with self.database.transaction() as session:
            session.add(
                RunRow(
                    id=str(identifier),
                    profile=profile,
                    config_reference=str(profile_path.resolve()),
                    owner_pid=1,
                    owner_host="test",
                    owner_token="test",
                    started_at=started,
                    finished_at=finished,
                    outcome="succeeded",
                )
            )
            session.flush()
            attempt = AttemptRow(
                id=str(uuid4()),
                run_id=str(identifier),
                plan="collect",
                started_at=started,
                finished_at=finished,
                outcome="succeeded",
            )
            session.add(attempt)
            session.flush()
            for _ in range(events):
                session.add(
                    EventRow(
                        occurred_at=started,
                        run_id=str(identifier),
                        attempt_id=attempt.id,
                        profile=profile,
                        severity="debug",
                        operation="fixture",
                        message="evidence",
                        details={},
                    )
                )
        return identifier

    def preview(self, request: CleanupRequest | None = None) -> CleanupPreview:
        """Use the actual ownership and dry-run path."""
        result = self.cleanup.execute(
            request or CleanupRequest(),
            lambda _: pytest.fail("Preview asked for confirmation"),
            dry_run=True,
            now=self.now,
        )
        assert result is not None
        return result


def test_latest_protection_uses_only_current_profile_paths(
    database: Database, tmp_path: Path
) -> None:
    """Removed profiles and relocated configs age out unless a run is explicitly kept."""
    fixture = CleanupFixture(database, tmp_path)
    retired = fixture.run(60, profile="retired")
    obsolete = fixture.run(40, profile="facebook")
    selected = fixture.run(50, profile="facebook")
    current = fixture.run(90, profile="facebook")
    recent = fixture.run(2, profile="retired")
    fixture.configuration.path("profiles", "retired").unlink()
    with database.transaction() as session:
        for identifier in (obsolete, selected):
            row = session.get(RunRow, str(identifier))
            assert row is not None
            row.config_reference = str(tmp_path / str(identifier) / "facebook.toml")
    request = CleanupRequest(keep_run=[selected])
    preview = fixture.preview(request)
    assert {run.id for run in preview.protected_runs} == {str(current), str(selected)}
    assert preview.counts.events == preview.counts.runs == 2
    result = fixture.cleanup.execute(request, lambda _: True, now=fixture.now)
    assert result is not None and result.counts == preview.counts
    with database.read() as session:
        assert set(session.scalars(select(RunRow.id))) == {str(current), str(selected), str(recent)}
        assert session.get(RunRow, str(retired)) is None
    fixture.configuration.path("profiles", "facebook").unlink()
    preview = fixture.preview()
    assert preview.protected_runs == []
    assert preview.counts.events == preview.counts.runs == 2


def test_policy_preserves_complete_recent_latest_and_selected_runs(
    database: Database,
    tmp_path: Path,
) -> None:
    fixture = CleanupFixture(database, tmp_path)
    old = fixture.run(40)
    middle = fixture.run(10)
    recent = fixture.run(2, duration=20)
    latest_old = fixture.run(90, profile="infrequent")
    selected = fixture.run(50)
    request = CleanupRequest(keep_run=[selected])
    preview = fixture.preview(request)
    assert preview.event_cutoff == fixture.now - timedelta(days=7)
    assert preview.summary_cutoff == fixture.now - timedelta(days=30)
    assert preview.counts.events == 2
    assert preview.counts.runs == preview.counts.attempts == 1
    assert {run.id for run in preview.protected_runs} == {
        str(recent),
        str(latest_old),
        str(selected),
    }
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(EventRow)) == 5
    result = fixture.cleanup.execute(request, lambda _: True, now=fixture.now)
    assert result is not None and result.counts == preview.counts
    with database.read() as session:
        assert session.get(RunRow, str(old)) is None
        assert session.get(RunRow, str(middle)) is not None
        assert set(session.scalars(select(EventRow.run_id))) == {
            str(recent),
            str(latest_old),
            str(selected),
        }


def test_artifact_files_exports_and_tombstones_match_preview(
    database: Database,
    tmp_path: Path,
) -> None:
    fixture = CleanupFixture(database, tmp_path)
    old = fixture.run(40)
    middle = fixture.run(10)
    latest = fixture.run(90, profile="infrequent")
    fixture.run(0)
    references = [
        fixture.artifacts.write_text(
            "snapshot",
            "evidence",
            fixture.now - timedelta(days=days),
            run_id=RunId(value=run),
        )
        for run, days in ((old, 40), (middle, 10), (latest, 90))
    ]
    exported = fixture.artifacts.write_text(
        "export",
        "bundle",
        fixture.now - timedelta(days=40),
        run_id=RunId(value=old),
    )
    event_owned = fixture.artifacts.write_text(
        "snapshot",
        "event-owned evidence",
        fixture.now - timedelta(days=90),
    )
    with database.transaction() as session:
        row = session.get(ArtifactRow, str(event_owned.id))
        assert row is not None
        row.event_id = session.scalar(select(EventRow.id).where(EventRow.run_id == str(latest)))
    preview = fixture.preview()
    assert preview.counts.artifact_files == preview.counts.artifacts == 2
    assert preview.counts.artifact_bytes == 16
    assert preview.counts.artifact_metadata == 1
    result = fixture.cleanup.execute(CleanupRequest(), lambda _: True, now=fixture.now)
    assert result is not None and result.counts == preview.counts
    with database.read() as session:
        assert session.get(ArtifactRow, str(references[0].id)) is None
    assert fixture.artifacts.reference(references[1].id).availability == "expired"
    assert fixture.artifacts.reference(references[2].id).availability == "available"
    assert fixture.artifacts.reference(exported.id).availability == "available"
    assert fixture.artifacts.reference(event_owned.id).availability == "available"
    request = CleanupRequest(include_exports=True)
    preview = fixture.preview(request)
    assert preview.counts.artifact_files == 1 and preview.counts.artifact_bytes == 6
    result = fixture.cleanup.execute(request, lambda _: True, now=fixture.now)
    assert result is not None and result.counts == preview.counts


def test_hour_override_disabled_retention_and_declined_cleanup(
    database: Database,
    tmp_path: Path,
) -> None:
    fixture = CleanupFixture(database, tmp_path)
    fixture.run(1)
    fixture.run(0)
    fixture.settings.delete_events = fixture.settings.delete_artifacts = False
    assert fixture.preview().counts.events == 0
    request = CleanupRequest(keep_events=timedelta(hours=1))
    preview = fixture.preview(request)
    assert preview.counts.events == 1 and preview.counts.runs == 0
    assert fixture.cleanup.execute(request, lambda _: False, now=fixture.now) is None
    assert fixture.preview(request).counts.events == 1
    with pytest.raises(ConfigurationError, match="not found"):
        fixture.preview(CleanupRequest(keep_run=[uuid4()]))


def test_active_artifact_prevents_event_and_run_deletion(
    database: Database, tmp_path: Path
) -> None:
    fixture = CleanupFixture(database, tmp_path)
    old = fixture.run(40)
    fixture.run(0)
    artifact = fixture.artifacts.write_text(
        "snapshot",
        "live",
        fixture.now - timedelta(days=40),
        run_id=RunId(value=old),
    )
    with database.transaction() as session:
        row = session.get(ArtifactRow, str(artifact.id))
        assert row is not None
        row.active = True
        row.event_id = session.scalar(select(EventRow.id).where(EventRow.run_id == str(old)))
    preview = fixture.preview()
    assert preview.counts.events == preview.counts.runs == preview.counts.artifacts == 0


def test_cleanup_batches_resume_and_preserve_event_cursor_gaps(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = CleanupFixture(database, tmp_path)
    fixture.run(40, events=5)
    fixture.run(0)
    fixture.cleanup.batch_size = 2
    with database.read() as session:
        position = EventStream.state(session).high_water
    original = EventStream.record_deletions
    calls = 0

    def interrupt(session: Session, identifiers: Iterable[int]) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("interrupted cleanup")
        original(session, identifiers)

    with monkeypatch.context() as patch:
        patch.setattr(EventStream, "record_deletions", interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            fixture.cleanup.execute(CleanupRequest(), lambda _: True, now=fixture.now)
    assert fixture.preview().counts.events == 3
    result = fixture.cleanup.execute(CleanupRequest(), lambda _: True, now=fixture.now)
    assert result is not None and result.counts.events == 3
    with database.read() as session:
        assert EventStream.state(session).high_water == position
    page = EventReader(database).scan(LocalEventQuery(after_event_id=0, severity="debug"))
    assert page.batch.notices
    assert len(page.batch.events) == 1


@pytest.mark.parametrize("alias", ["original", "symlink", "hardlink"])
def test_cross_process_collections_share_lock_and_exclude_cleanup(
    database: Database,
    tmp_path: Path,
    alias: str,
) -> None:
    fixture = CleanupFixture(database, tmp_path)
    worker = Worker(database, "collection")
    path = Path(str(database.engine.url.database))
    if alias != "original":
        alternative = tmp_path / f"{alias}.sqlite3"
        if alias == "symlink":
            alternative.symlink_to(path)
        else:
            alternative.hardlink_to(path)
        path = alternative
    other = Database(URL.create("sqlite", database=str(path)))
    try:
        assert worker.line() == "ready"
        with Ownership(other).collection():
            with pytest.raises(OwnershipUnavailable, match="collection or cleanup"):
                fixture.preview()
        worker.stop()
        with Ownership(other).collection(cleanup=True):
            with pytest.raises(OwnershipUnavailable, match="cleanup is active"):
                with Ownership(database).collection():
                    pytest.fail("Collector started during maintenance")
        fixture.preview()
    finally:
        worker.stop()
        other.close()


def test_collection_holds_guard_during_browser_work_and_rejects_cleanup() -> None:
    fixture = RunnerFixture()
    cleanup = DiagnosticCleanup(
        fixture.database,
        fixture.setup.settings.diagnostics,
        ArtifactStore(
            fixture.setup.paths.state_dir,
            fixture.database,
            fixture.setup.settings.diagnostics,
            SecretRedactor(),
        ),
        ConfigurationLoader(fixture.setup.paths.config_dir),
    )

    def worker() -> MemoryWorker:
        with pytest.raises(OwnershipUnavailable):
            cleanup.execute(CleanupRequest(), lambda _: True, dry_run=True)
        return MemoryWorker()

    fixture.service.worker_factory = worker
    try:
        with Ownership(fixture.database).collection(cleanup=True):
            with pytest.raises(OwnershipUnavailable, match="cleanup is active"):
                fixture.service.run("default")
        assert fixture.count(RunRow) == 0
        assert fixture.service.run("default").run.outcome == "succeeded"
    finally:
        fixture.database.close()


def test_nonterminal_history_requires_reconciliation_without_dry_run_mutation(
    database: Database,
    tmp_path: Path,
) -> None:
    fixture = CleanupFixture(database, tmp_path)
    identifier = fixture.run(40)
    with database.transaction() as session:
        row = session.get(RunRow, str(identifier))
        assert row is not None
        row.outcome, row.finished_at = "running", None
    with pytest.raises(OwnershipUnavailable, match="audre status"):
        fixture.preview()
    with database.read() as session:
        row = session.get(RunRow, str(identifier))
        assert row is not None and row.outcome == "running"


def test_vacuum_runs_after_deletion_under_same_exclusive_lock(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deletion and compaction share ownership while IDs and event cursors survive rebuilding."""
    fixture = CleanupFixture(database, tmp_path)
    old = fixture.run(40, events=20)
    latest = fixture.run(0)
    with database.transaction() as session:
        for row in session.scalars(select(EventRow).where(EventRow.run_id == str(old))):
            row.message = "large evidence " * 4000
    with database.read() as session:
        state = EventStream.state(session)
        stream = state.generation, state.high_water, state.cursor_key
    compact = SQLiteCompaction.compact
    calls = 0

    def checked(compactor: SQLiteCompaction, result: CompactionResult) -> None:
        nonlocal calls
        calls += 1
        with database.read() as session:
            assert session.get(RunRow, str(old)) is None
        with pytest.raises(OwnershipUnavailable):
            with Ownership(database).collection():
                pytest.fail("Collection started before VACUUM finished")
        compact(compactor, result)

    monkeypatch.setattr(SQLiteCompaction, "compact", checked)
    fixture.preview()
    assert calls == 0
    result = fixture.cleanup.execute(CleanupRequest(), lambda _: True, now=fixture.now)
    assert calls == 1
    assert result is not None and result.compaction is not None
    assert result.compaction.error is None
    assert result.compaction.after_bytes is not None
    assert result.compaction.after_bytes < result.compaction.before_bytes
    with database.read() as session:
        assert session.get(RunRow, str(latest)) is not None
        state = EventStream.state(session)
        assert (state.generation, state.high_water, state.cursor_key) == stream


def test_cleanup_process_excludes_new_collectors_and_releases_after_death(
    database: Database,
) -> None:
    """An independent cleanup owner prevents runs, and kernel ownership survives no dead process."""
    worker = Worker(database, "cleanup")
    try:
        assert worker.line() == "ready"
        with pytest.raises(OwnershipUnavailable):
            with Ownership(database).collection():
                pytest.fail("Collector ignored the cleanup process")
        worker.stop()
        with Ownership(database).collection():
            pass
    finally:
        worker.stop()


def test_sqlite_vacuum_error_preserves_committed_cleanup_result(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real SQLite rejection is reported without losing already committed deletion counts."""
    fixture = CleanupFixture(database, tmp_path)
    old = fixture.run(40)
    fixture.run(0)
    connection = SQLiteCompaction.connection

    def authorize(
        operation: int,
        first: str | None,
        second: str | None,
        name: str | None,
        trigger: str | None,
    ) -> int:
        del first, second, name, trigger
        return sqlite3.SQLITE_DENY if operation == sqlite3.SQLITE_ATTACH else sqlite3.SQLITE_OK

    @contextmanager
    def rejecting(compactor: SQLiteCompaction) -> Generator[sqlite3.Connection]:
        with connection(compactor) as driver:
            driver.set_authorizer(authorize)
            try:
                yield driver
            finally:
                driver.set_authorizer(None)

    monkeypatch.setattr(SQLiteCompaction, "connection", rejecting)
    result = fixture.cleanup.execute(CleanupRequest(), lambda _: True, now=fixture.now)
    assert result is not None and result.counts.events == 1
    assert result.compaction is not None and result.compaction.error is not None
    assert result.compaction.after_bytes is None
    with database.read() as session:
        assert session.get(RunRow, str(old)) is None
    with Ownership(database).collection():
        pass
