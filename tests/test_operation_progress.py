"""Verify bounded maintenance notices, useful intermediate counts and output isolation."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select, func

from audre.diagnostics.cleanup import CleanupRequest
from audre.diagnostics.operation_progress import OperationProgress
from audre.storage.archive import TableArchive
from audre.storage.backup import BackupService
from audre.storage.database import Database
from audre.storage.tables import EntityRow, EventRow
from .test_diagnostic_cleanup import CleanupFixture


class MaintenanceClock:
    """Advance only reported work, never wall-clock time."""

    def __init__(self, step: float = 0) -> None:
        self.time: float = 0
        self.step: float = step

    def read(self) -> float:
        self.time += self.step
        return self.time


def test_progress_limits_frequency_and_tolerates_display_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow operation reports at five seconds and phase changes remain immediate."""
    clock = MaintenanceClock()
    monkeypatch.setattr("audre.diagnostics.operation_progress.monotonic", clock.read)
    messages: list[str] = []
    progress = OperationProgress("Test", messages.append)
    progress.report("working", "0 rows")
    for count in range(1, 50):
        clock.time = count / 10
        progress.report("working", f"{count} rows")
    assert len(messages) == 1
    clock.time = 5
    progress.report("working", "50 rows")
    progress.report("completed", "50 rows")
    assert len(messages) == 3
    assert "50 rows" in messages[1]

    def broken(message: str) -> None:
        del message
        raise BrokenPipeError

    OperationProgress("Test", broken).report("completed")


def test_backup_reports_rows_before_archive_publication(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report intermediate rows during a large table without mutating the source database."""
    clock = MaintenanceClock(5)
    monkeypatch.setattr("audre.diagnostics.operation_progress.monotonic", clock.read)
    monkeypatch.setattr(TableArchive, "BATCH_ROWS", 2)
    with database.transaction() as session:
        session.add_all(EntityRow(name=f"entity-{index}") for index in range(12))
    messages: list[str] = []
    path = tmp_path / "progress.tar.gz"

    def notify(message: str) -> None:
        messages.append(message)
        if "completed" not in message:
            assert not path.exists()

    manifest = BackupService(database).create(path, notify=notify)
    assert manifest.tables["entities"].rows == 12
    assert any("entities: 4 rows" in message for message in messages)
    assert "completed" in messages[-1] and "12 rows" in messages[-1]
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(EventRow)) == 0


def test_cleanup_reports_committed_batch_counts(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Intermediate notices correspond to committed event deletions, followed by final totals."""
    clock = MaintenanceClock(5)
    monkeypatch.setattr("audre.diagnostics.operation_progress.monotonic", clock.read)
    fixture = CleanupFixture(database, tmp_path)
    fixture.run(60, events=7)
    fixture.configuration.path("profiles", "default").unlink()
    fixture.cleanup.batch_size = 2
    messages: list[str] = []

    def notify(message: str) -> None:
        messages.append(message)
        if "deleting events" in message and "4 events" in message:
            with database.read() as session:
                assert session.scalar(select(func.count()).select_from(EventRow)) == 3

    result = fixture.cleanup.execute(
        CleanupRequest(), lambda _: True, now=fixture.now, notify=notify
    )
    assert result is not None and result.counts.events == 7
    assert any("deleting events" in message and "4 events" in message for message in messages)
    assert "completed" in messages[-1] and "7 events" in messages[-1]
