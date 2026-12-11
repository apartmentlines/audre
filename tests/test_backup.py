"""Exercise portable backup scope, consistency, bounded storage and confirmed restoration."""

from __future__ import annotations

import gzip
import json
import re
import shlex
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import URL, func, select, text

from audre.cli.main import Application
from audre.cli.options import InvocationOptions
from audre.config.paths import DirectoryOverrides
from audre.domain.contracts import Event
from audre.domain.errors import ConfigurationError
from audre.diagnostics.events import EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.storage.archive import ArchiveManifest, TableArchive
from audre.storage.backup import BackupService
from audre.storage.database import Database
from audre.storage.restore import ImportPreview, ImportService
from audre.storage.tables import Base, EntityRow, EventStreamRow, RecordRow, SearchIndexRow
from audre.search.writer import SearchWriter
from audre.domain.contracts import JsonObject
from .test_commands import CommandFixture, TerminalInput
from .test_commands import commands as command_fixture
from .test_retrieval_tracking import NOW, TrackingFixture

commands = command_fixture


class ArchiveFixture:
    """Edit small test archives while retaining valid manifests when testing relational damage."""

    @staticmethod
    def rewrite(
        path: Path, mutate: Callable[[dict[str, bytes]], None], *, rehash: bool = True
    ) -> None:
        """Replace chosen fixture members, optionally fixing their content checksums."""
        with tarfile.open(path, "r:gz") as bundle:
            members = {}
            for member in bundle:
                content = bundle.extractfile(member)
                assert content is not None
                members[member.name] = content.read()
        mutate(members)
        if rehash:
            import hashlib

            manifest = json.loads(members["manifest.json"])
            for name, table in manifest["tables"].items():
                parts = [
                    value for key, value in members.items() if key.startswith(f"tables/{name}/")
                ]
                table["sha256"] = hashlib.sha256(b"".join(parts)).hexdigest()
                table["rows"] = sum(len(value.splitlines()) for value in parts)
                table["parts"] = len(parts)
            members["manifest.json"] = TableArchive.encode(manifest)
        with tarfile.open(path, "w:gz") as bundle:
            for name, value in members.items():
                TableArchive.add(bundle, name, value)

    @staticmethod
    def rows(database: Database, full: bool = False) -> dict[str, list[tuple[Any, ...]]]:
        """Compare typed table values independently of the archive representation."""
        with database.read() as session:
            return {
                table.name: [
                    tuple(row)
                    for row in session.execute(select(table).order_by(*table.primary_key.columns))
                ]
                for table in TableArchive.tables(full)
            }


def test_data_round_trip_preserves_scope_history_and_forward_parents(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep extracted content and provenance while omitting accounts, events and search state."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    with database.transaction() as session:
        rows = list(session.scalars(select(RecordRow).order_by(RecordRow.id)))
        root, child = sorted(rows, key=lambda row: row.parent_id is not None)
        child.parent_id = None
        session.flush()
        root.parent_id = child.id
        root.payload = {
            "unicode": "日本語 café",
            "null": None,
            "bool": False,
            "nested": [1, {"value": "a\nb"}],
        }
        session.execute(
            Base.metadata.tables["users"]
            .insert()
            .values(
                id="account",
                username="private",
                password_hash="private-hash",
                credential_version=1,
                active=True,
            )
        )
        session.execute(
            Base.metadata.tables["record_revisions"]
            .insert()
            .values(
                record_id=root.id,
                entity=root.entity,
                schema_version=root.schema_version,
                snapshot={"original": "retained"},
                replaced_at=NOW,
                publication_id=root.last_publication_id,
            )
        )
    monkeypatch.setattr(TableArchive, "CHUNK_BYTES", 100)
    archive = tmp_path / "records.tar.gz"
    before = ArchiveFixture.rows(database)
    manifest = BackupService(database).create(archive)
    assert set(manifest.tables) == TableArchive.DATA_TABLES
    assert manifest.tables["records"].parts == 2
    assert archive.stat().st_mode & 0o777 == 0o600
    assert ArchiveFixture.rows(database) == before
    destination = Database(URL.create("sqlite", database=str(tmp_path / "restored.sqlite3")))
    previews: list[ImportPreview] = []

    def approve(preview: ImportPreview) -> bool:
        previews.append(preview)
        assert not Path(destination.engine.url.database or "").exists()
        return True

    try:
        restored = ImportService(destination).execute(archive, approve)
        assert restored == manifest and len(previews) == 1
        assert ArchiveFixture.rows(destination) == before
        with destination.read() as session:
            for name in ("users", "events", "runs", "search_records"):
                assert (
                    session.scalar(select(func.count()).select_from(Base.metadata.tables[name]))
                    == 0
                )
        with destination.transaction() as session:
            publication = dict(
                zip(Base.metadata.tables["publications"].columns.keys(), before["publications"][0])
            )
            original = publication.pop("id")
            publication["attempt_id"] = "new-attempt"
            session.execute(Base.metadata.tables["publications"].insert().values(**publication))
            assert (
                session.scalar(select(func.max(Base.metadata.tables["publications"].c.id)))
                > original
            )
    finally:
        destination.close()


def test_full_round_trip_reconciles_runtime_and_expired_event_counter(
    commands: CommandFixture, tmp_path: Path
) -> None:
    """Retain accounts and diagnostics without reviving ownership or the source search index."""
    commands.command("run default --non-interactive")
    source = commands.runner.database
    with source.transaction() as session:
        session.execute(
            Base.metadata.tables["users"]
            .insert()
            .values(
                id="account",
                username="private",
                password_hash="private-hash",
                credential_version=3,
                active=True,
            )
        )
        session.execute(
            Base.metadata.tables["runs"].update().values(outcome="running", finished_at=None)
        )
        state = session.get(EventStreamRow, 1)
        assert state is not None
        state.high_water += 100
        watermark = state.high_water
        state_generation = state.generation
        source_index = session.get(SearchIndexRow, 1)
        assert source_index is not None
        source_uid = source_index.uid
    archive = tmp_path / "full.tar.gz"
    manifest = BackupService(source).create(archive, full=True)
    assert set(manifest.tables) == set(Base.metadata.tables)
    destination = Database(URL.create("sqlite", database=str(tmp_path / "full.sqlite3")))
    try:
        ImportService(destination).execute(archive, lambda preview: True)
        with destination.read() as session:
            assert (
                session.scalar(select(Base.metadata.tables["users"].c.password_hash))
                == "private-hash"
            )
            assert set(session.scalars(select(Base.metadata.tables["runs"].c.outcome))) == {
                "interrupted"
            }
            stream = session.get(EventStreamRow, 1)
            index = session.get(SearchIndexRow, 1)
            assert stream is not None and index is not None
            assert stream.generation != state_generation and stream.high_water == watermark
            assert index.uid != source_uid and index.task_id is None
        identifier = EventWriter(destination, SecretRedactor()).append(
            Event(
                occurred_at=NOW,
                severity="info",
                operation="restored.test",
                message="After restore",
            )
        )
        assert identifier is not None and identifier > watermark
    finally:
        destination.close()


def test_backup_overwrite_is_atomic_and_never_replaces_source(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupted replacement retains the old file and removes all partial output."""
    path = tmp_path / "backup.tar.gz"
    path.write_bytes(b"old archive")
    service = BackupService(database)
    with pytest.raises(ConfigurationError, match="--force"):
        service.create(path)
    write = TableArchive.write

    def fail(*args: Any, **kwargs: Any) -> ArchiveManifest:
        write(*args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(TableArchive, "write", fail)
        with pytest.raises(KeyboardInterrupt):
            service.create(path, force=True)
    assert path.read_bytes() == b"old archive"
    assert not list(tmp_path.glob(".audre-backup-*"))
    service.create(path, force=True)
    with path.open("rb") as stream:
        assert TableArchive.read(stream).scope == "data"
    with pytest.raises(ConfigurationError, match="source database"):
        service.create(Path(database.engine.url.database or ""), force=True)


def test_export_uses_one_snapshot_during_concurrent_publication(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new publication between table members cannot mix data from different snapshots."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    before = ArchiveFixture.rows(database)
    add = TableArchive.add
    changed = False

    def add_and_publish(bundle: tarfile.TarFile, name: str, content: bytes) -> None:
        nonlocal changed
        add(bundle, name, content)
        if not changed:
            changed = True
            other = TrackingFixture(database, entity="concurrent", community="other")
            other.publish(other.collection())

    monkeypatch.setattr(TableArchive, "add", add_and_publish)
    archive = tmp_path / "snapshot.tar.gz"
    BackupService(database).create(archive)
    target = Database(URL.create("sqlite", database=str(tmp_path / "snapshot.sqlite3")))
    try:
        ImportService(target).execute(archive, lambda preview: True)
        assert ArchiveFixture.rows(target) == before
        assert "concurrent" in [row[0] for row in ArchiveFixture.rows(database)["entities"]]
    finally:
        target.close()


@pytest.mark.parametrize(
    "damage",
    [
        "checksum",
        "foreign_key",
        "duplicate",
        "schema",
        "truncated",
        "gzip_crc",
        "gzip_data",
        "path",
    ],
)
def test_invalid_archives_are_rejected_before_confirmation(
    database: Database, tmp_path: Path, damage: str
) -> None:
    """Never prompt or create destination storage for damaged or incompatible input."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    archive = tmp_path / "invalid.tar.gz"
    BackupService(database).create(archive)

    def mutate(members: dict[str, bytes]) -> None:
        name = "tables/records/00000000.jsonl"
        rows = [json.loads(line) for line in members[name].splitlines()]
        columns = list(Base.metadata.tables["records"].columns.keys())
        if damage in {"checksum", "foreign_key"}:
            rows[0][columns.index("parent_id")] = 999999
        elif damage == "duplicate":
            rows.append(rows[0])
        elif damage == "schema":
            manifest = json.loads(members["manifest.json"])
            manifest["schema_revision"] = "unknown"
            members["manifest.json"] = TableArchive.encode(manifest)
        elif damage == "path":
            members["../../escape"] = b"unsafe"
        members[name] = b"".join(TableArchive.encode(row) + b"\n" for row in rows)

    if damage == "truncated":
        archive.write_bytes(archive.read_bytes()[:-8])
    elif damage == "gzip_crc":
        content = bytearray(archive.read_bytes())
        content[-8] ^= 1
        archive.write_bytes(content)
    elif damage == "gzip_data":
        content = bytearray(gzip.compress(b"invalid archive"))
        content[10] = (content[10] & ~6) | 6
        archive.write_bytes(content)
    else:
        ArchiveFixture.rewrite(archive, mutate, rehash=damage != "checksum")
    path = tmp_path / "should-not-exist.sqlite3"
    target = Database(URL.create("sqlite", database=str(path)))

    def unexpected(preview: ImportPreview) -> bool:
        pytest.fail(f"Invalid archive reached confirmation: {preview.path}")

    try:
        with pytest.raises(ConfigurationError):
            ImportService(target).execute(archive, unexpected)
        assert not path.exists()
        assert not (tmp_path.parent / "escape").exists()
    finally:
        target.close()


def test_confirmation_rechecks_destination_and_rolls_back_failed_load(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A newly populated target and a late constraint failure cannot cause partial imports."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    archive = tmp_path / "valid.tar.gz"
    BackupService(database).create(archive)
    target = Database(URL.create("sqlite", database=str(tmp_path / "target.sqlite3")))
    target.upgrade()

    def populate(preview: ImportPreview) -> bool:
        del preview
        with target.transaction() as session:
            session.add(EntityRow(name="concurrent"))
        return True

    try:
        with pytest.raises(ConfigurationError, match="empty"):
            ImportService(target).execute(archive, populate)
        with target.transaction() as session:
            session.execute(Base.metadata.tables["entities"].delete())
            session.execute(
                text(
                    "CREATE TRIGGER reject_import BEFORE INSERT ON records "
                    + "BEGIN SELECT RAISE(ABORT, 'controlled failure'); END"
                )
            )
        with pytest.raises(ConfigurationError, match="rolled back"):
            ImportService(target).execute(archive, lambda preview: True)
        assert all(not rows for rows in ArchiveFixture.rows(target).values())

        def interrupt(*args: object) -> None:
            del args
            raise KeyboardInterrupt

        monkeypatch.setattr(ImportService, "reconcile", interrupt)
        with target.transaction() as session:
            session.execute(text("DROP TRIGGER reject_import"))
        with pytest.raises(KeyboardInterrupt):
            ImportService(target).execute(archive, lambda preview: True)
        assert all(not rows for rows in ArchiveFixture.rows(target).values())
    finally:
        target.close()


def test_cli_and_repl_share_paths_confirmation_and_machine_output(
    commands: CommandFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Expose both commands with filename completion, explicit automation and safe cancellation."""
    commands.command("run default --non-interactive")
    monkeypatch.setattr(commands.shell.resolver, "cwd", tmp_path)
    result = commands.command("backup")
    assert result["status"] == "success"
    path = Path(result["data"]["path"])
    assert path.parent == tmp_path
    assert re.fullmatch(r"\d{8}T\d{6}-audre-backup.tar.gz", path.name)
    assert "--force" in commands.complete("backup --")
    assert "--yes" in commands.complete("import --")
    assert any(path.name in item for item in commands.complete(f"import {tmp_path}/"))
    custom = "custom name.tar.gz"
    assert commands.command(f"backup {shlex.quote(custom)}")["status"] == "success"
    assert commands.command(f"backup {shlex.quote(custom)}")["status"] == "configuration"
    assert commands.command(f"backup {shlex.quote(custom)} --force")["status"] == "success"
    target = tmp_path / "new-data"
    command = f"import {shlex.quote(str(path))} --data-dir {target}"
    assert commands.command(command + " --non-interactive")["status"] == "configuration"
    assert not target.exists()
    commands.shell.stdin = TerminalInput()

    def decline(*args: object, **kwargs: object) -> str:
        del args, kwargs
        return ""

    def approve(*args: object, **kwargs: object) -> str:
        del args, kwargs
        return "yes"

    monkeypatch.setattr(commands.shell, "read_input", decline)
    assert commands.command(command)["status"] == "cancelled"
    assert not target.exists()
    monkeypatch.setattr(commands.shell, "read_input", approve)
    assert commands.command(command)["data"]["imported"] is True
    assert commands.command(command + " --yes --non-interactive")["status"] == "configuration"
    assert commands.command(command + " --force --non-interactive")["status"] == "success"
    direct = tmp_path / "direct-data"
    assert (
        Application().run(
            ["import", str(path), "--data-dir", str(direct), "--yes", "--non-interactive", "--json"]
        )
        == 0
    )
    commands.shell.defaults = InvocationOptions(directories=DirectoryOverrides(data_dir=target))
    assert (direct / "audre.sqlite3").is_file()


def test_compressed_chunks_do_not_stage_uncompressed_payloads(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Archive members stay bounded for ordinary rows and no table spool is written to disk."""
    with database.transaction() as session:
        session.execute(
            Base.metadata.tables["entities"].insert(),
            [{"name": f"entity-{index:06d}"} for index in range(5000)],
        )
    monkeypatch.setattr(TableArchive, "CHUNK_BYTES", 1024)
    path = tmp_path / "chunks.tar.gz"
    BackupService(database).create(path)
    with tarfile.open(path, "r:gz") as bundle:
        members = bundle.getmembers()
        data = [member for member in members if member.name.startswith("tables/")]
        assert len(data) > 10 and all(member.size <= 1024 for member in data)
    assert not list(tmp_path.glob(".audre-backup-*"))
    assert path.stat().st_size < len(gzip.decompress(path.read_bytes())) / 5


@pytest.mark.parametrize("outcome", ["success", "unavailable", "interrupted"])
def test_import_search_result_distinguishes_committed_database(
    commands: CommandFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    """Rebuild only after data commit, and retain an actionable result when indexing fails."""
    commands.command("run default --non-interactive")
    archive = tmp_path / "search.tar.gz"
    BackupService(commands.runner.database).create(archive)
    configuration = commands.runner.setup.paths.config_dir / "audre.toml"
    configuration.write_text(
        configuration.read_text().replace(
            "[meilisearch]\nenabled = false", "[meilisearch]\nenabled = true"
        )
    )
    calls: list[int] = []

    def sync(writer: SearchWriter) -> JsonObject:
        with writer.database.read() as session:
            calls.append(session.scalar(select(func.count()).select_from(RecordRow)) or 0)
        if outcome == "unavailable":
            raise RuntimeError("Controlled search outage")
        if outcome == "interrupted":
            raise KeyboardInterrupt
        return {"remaining": 0}

    monkeypatch.setattr(SearchWriter, "sync", sync)
    target = tmp_path / "search-target"
    result = commands.command(f"import {archive} --data-dir {target} --yes")
    assert calls == [2]
    assert result["data"]["imported"] is True
    assert result["status"] == ("success" if outcome == "success" else "search_pending")
    assert commands.shell.command_status == (0 if outcome == "success" else 1)
    if outcome != "success":
        assert "audre search sync" in result["data"]["message"]


def test_archive_changed_during_confirmation_is_rolled_back(
    database: Database, tmp_path: Path
) -> None:
    """A valid replacement manifest cannot authorize data that was absent from the preview."""
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    archive = tmp_path / "changed.tar.gz"
    BackupService(database).create(archive)
    target = Database(URL.create("sqlite", database=str(tmp_path / "changed.sqlite3")))

    def confirm(preview: ImportPreview) -> bool:
        def change(members: dict[str, bytes]) -> None:
            manifest = json.loads(members["manifest.json"])
            manifest["created_at"] = "2026-01-01T00:00:00+00:00"
            members["manifest.json"] = TableArchive.encode(manifest)

        ArchiveFixture.rewrite(preview.path, change)
        return True

    try:
        with pytest.raises(ConfigurationError, match="changed after validation"):
            ImportService(target).execute(archive, confirm)
        assert all(not rows for rows in ArchiveFixture.rows(target).values())
    finally:
        target.close()
