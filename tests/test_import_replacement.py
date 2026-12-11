"""Verify replacement authorization, schema upgrades and transactional recovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import URL, func, select, text

from audre.domain.errors import ConfigurationError
from audre.storage.backup import BackupService
from audre.storage.database import Database
from audre.storage.restore import ImportPreview, ImportService
from audre.storage.tables import Base, EntityRow
from .test_backup import ArchiveFixture
from .test_commands import CommandFixture, TerminalInput
from .test_commands import commands as command_fixture
from .test_retrieval_tracking import TrackingFixture

commands = command_fixture


@pytest.mark.parametrize("full", [False, True])
def test_replace_all_data_and_runtime_state(database: Database, tmp_path: Path, full: bool) -> None:
    """Replace overlapping records and remove accounts and events absent from the archive."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    expected = ArchiveFixture.rows(database)
    archive = tmp_path / "replace.tar.gz"
    BackupService(database).create(archive, full=full)
    other = TrackingFixture(database, entity="obsolete", community="obsolete")
    other.publish(other.collection())
    with database.transaction() as session:
        session.execute(
            Base.metadata.tables["users"]
            .insert()
            .values(
                id="old", username="old", password_hash="hash", credential_version=1, active=True
            )
        )
        session.execute(Base.metadata.tables["event_stream"].update().values(high_water=500))
        session.execute(
            Base.metadata.tables["search_index"]
            .update()
            .values(endpoint="http://example.test", task_id=123, submitted={"old": "value"})
        )
    before = ArchiveFixture.rows(database, full=True)

    def decline(preview: ImportPreview) -> bool:
        assert preview.existing.populated
        return False

    assert ImportService(database).execute(archive, decline) is None
    assert ArchiveFixture.rows(database, full=True) == before
    assert ImportService(database).execute(archive, lambda _: True) is not None
    assert ArchiveFixture.rows(database) == expected
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(Base.metadata.tables["users"])) == 0
        assert session.scalar(select(Base.metadata.tables["event_stream"].c.high_water)) == 0


def test_failed_replacement_restores_existing_data(database: Database, tmp_path: Path) -> None:
    """A load constraint failure rolls back deletion when no schema migration is needed."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    archive = tmp_path / "failure.tar.gz"
    BackupService(database).create(archive)
    with database.transaction() as session:
        session.add(EntityRow(name="keep-on-failure"))
        session.execute(
            text(
                "CREATE TRIGGER reject_import BEFORE INSERT ON records "
                + "BEGIN SELECT RAISE(ABORT, 'controlled failure'); END"
            )
        )
    before = ArchiveFixture.rows(database, full=True)
    with pytest.raises(ConfigurationError, match="rolled back"):
        ImportService(database).execute(archive, lambda _: True)
    assert ArchiveFixture.rows(database, full=True) == before


@pytest.mark.parametrize("revision", ["0001", "0006", "0011"])
@pytest.mark.parametrize("populated", [False, True])
def test_import_upgrades_destination_after_confirmation(
    database: Database, tmp_path: Path, revision: str, populated: bool
) -> None:
    """Clear using the actual destination schema before applying missing migrations."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    archive = tmp_path / "upgrade.tar.gz"
    BackupService(database).create(archive)
    target = Database(URL.create("sqlite", database=str(tmp_path / "older.sqlite3")))
    try:
        with target.engine.begin() as connection:
            config = target.migration_config()
            config.attributes["connection"] = connection
            command.upgrade(config, revision)
        if populated:
            with target.transaction() as session:
                session.add(EntityRow(name="old-data"))

        def confirm(preview: ImportPreview) -> bool:
            assert preview.existing.revision == revision
            assert preview.existing.populated == populated
            return True

        assert ImportService(target).execute(archive, lambda _: False) is None
        with target.read() as session:
            assert session.scalar(text("SELECT version_num FROM alembic_version")) == revision
        assert ImportService(target).execute(archive, confirm) is not None
        assert ArchiveFixture.rows(target) == ArchiveFixture.rows(database)
    finally:
        target.close()


def test_invalid_archive_never_clears_populated_destination(
    database: Database, tmp_path: Path
) -> None:
    """Destructive approval cannot bypass archive validation."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    before = ArchiveFixture.rows(database, full=True)
    archive = tmp_path / "invalid.tar.gz"
    archive.write_bytes(b"not an archive")
    with pytest.raises(ConfigurationError):
        ImportService(database).execute(archive, lambda _: pytest.fail("Invalid archive prompted"))
    assert ArchiveFixture.rows(database, full=True) == before


@pytest.mark.parametrize("schema_change", ["unrelated_table", "unknown_revision"])
def test_replacement_rejects_unrecognized_destination(
    database: Database, tmp_path: Path, schema_change: str
) -> None:
    """Replacement approval is limited to recognized AUDRE databases."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    archive = tmp_path / "recognized.tar.gz"
    BackupService(database).create(archive)
    with database.transaction() as session:
        if schema_change == "unrelated_table":
            session.execute(text("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)"))
        else:
            session.execute(text("UPDATE alembic_version SET version_num = 'unknown'"))
    before = ArchiveFixture.rows(database, full=True)
    with pytest.raises(ConfigurationError, match="schema"):
        ImportService(database).execute(archive, lambda _: pytest.fail("Unexpected confirmation"))
    assert ArchiveFixture.rows(database, full=True) == before


def test_replacement_cli_requires_force_or_deletion_confirmation(
    commands: CommandFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Neither --yes nor noninteractive mode silently grants data deletion."""
    database = commands.runner.database
    archive = tmp_path / "empty.tar.gz"
    BackupService(database).create(archive)
    with database.transaction() as session:
        session.add(EntityRow(name="delete-me"))
    invocation = f"import {archive}"
    result = commands.command(invocation + " --yes --non-interactive")
    assert result["status"] == "configuration"
    assert "--force" in result["data"]["message"]
    assert "ALL existing destination database data" in capsys.readouterr().err
    commands.shell.stdin = TerminalInput()
    prompts: list[str] = []

    def reply(prompt: str, **kwargs: Any) -> str:
        del kwargs
        prompts.append(prompt)
        return "no"

    monkeypatch.setattr(commands.shell, "read_input", reply)
    assert commands.command(invocation)["status"] == "cancelled"
    assert "Delete ALL" in prompts[-1]
    with database.read() as session:
        assert session.get(EntityRow, "delete-me") is not None

    def approve(*args: Any, **kwargs: Any) -> str:
        del args, kwargs
        return "yes"

    monkeypatch.setattr(commands.shell, "read_input", approve)
    assert commands.command(invocation)["status"] == "success"
    with database.read() as session:
        assert session.get(EntityRow, "delete-me") is None
