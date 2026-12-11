"""Opt-in archive round trips through disposable databases on a real server."""

from __future__ import annotations

import os
import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import URL, create_engine, select, func
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from audre.storage.backup import BackupService
from audre.storage.database import Database
from audre.storage.restore import ImportService
from audre.storage.schema import DatabaseSchema
from audre.storage.locks import OwnershipUnavailable
from audre.cli.main import Application
from audre.storage.tables import RecordRow, EventStreamRow, EventRow, UserRow, EntityRow
from .test_backup import ArchiveFixture
from .test_retrieval_tracking import NOW, TrackingFixture


class ServerDatabase:
    """Own only uniquely named test databases created by this test process."""

    @staticmethod
    def event(database: Database) -> int:
        """Exercise generated event identifiers independently of local live notification transport."""
        with database.transaction() as session:
            event = EventRow(
                occurred_at=NOW,
                severity="info",
                operation="backup.test",
                message="Retained event",
                details={},
            )
            session.add(event)
            session.flush()
            return event.id

    @staticmethod
    @contextmanager
    def create(url: str, revision: str = "head") -> Generator[Database]:
        """Create and always drop an isolated schema using an explicitly selected test server."""
        parsed = make_url(url)
        admin = create_engine(parsed, isolation_level="AUTOCOMMIT", hide_parameters=True)
        name = f"audre_backup_test_{uuid4().hex}"
        quoted = admin.dialect.identifier_preparer.quote(name)
        database = Database(parsed.set(database=name))
        try:
            with admin.connect() as connection:
                suffix = (
                    " CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
                    if admin.dialect.name in {"mysql", "mariadb"}
                    else ""
                )
                connection.exec_driver_sql(f"CREATE DATABASE {quoted}{suffix}")
            try:
                with database.engine.begin() as connection:
                    config = database.migration_config()
                    config.attributes["connection"] = connection
                    command.upgrade(config, revision)
                yield database
            finally:
                database.close()
                with admin.connect() as connection:
                    connection.exec_driver_sql(f"DROP DATABASE {quoted}")
        finally:
            admin.dispose()


@pytest.mark.live
@pytest.mark.parametrize("direction", ["sqlite_to_server", "server_to_sqlite"])
@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("replace", [False, True])
def test_cross_database_backup_round_trip(
    tmp_path: Path, direction: str, full: bool, replace: bool
) -> None:
    """Preserve types, timestamps, identifiers and relationships across database engines."""
    url = os.environ.get("AUDRE_TEST_BACKUP_DATABASE_URL")
    if not url:
        pytest.skip(
            "Set AUDRE_TEST_BACKUP_DATABASE_URL to a disposable PostgreSQL/MariaDB/MySQL test server"
        )
    sqlite = Database(URL.create("sqlite", database=str(tmp_path / "portable.sqlite3")))
    sqlite.upgrade()
    try:
        with ServerDatabase.create(url) as server:
            source, target = (
                (sqlite, server) if direction == "sqlite_to_server" else (server, sqlite)
            )
            fixture = TrackingFixture(source)
            fixture.publish(fixture.collection())
            ServerDatabase.event(source)
            with source.transaction() as session:
                record = session.scalars(select(RecordRow)).first()
                assert record is not None
                record.payload = {
                    "unicode": "日本語 café",
                    "null": None,
                    "enabled": False,
                    "nested": [1, 1.25],
                }
                record.retrieved_at = record.retrieved_at.replace(microsecond=654321)
                stream = session.get(EventStreamRow, 1)
                assert stream is not None
                stream.high_water = 100
                session.add(
                    UserRow(
                        id="reader",
                        username="reader",
                        password_hash="private",
                        credential_version=2,
                        active=True,
                    )
                )
            with pytest.raises(DBAPIError), source.transaction() as session:
                record = session.scalars(select(RecordRow)).first()
                assert record is not None
                record.parent_id = record.id
            expected = ArchiveFixture.rows(source)
            archive = tmp_path / "portable.tar.gz"
            BackupService(source).create(archive, full=full)
            if replace:
                previous = TrackingFixture(target, entity="obsolete", community="obsolete")
                previous.publish(previous.collection())
                ServerDatabase.event(target)
            config = tmp_path / "restore-config"
            config.mkdir()
            destination_url = target.engine.url.render_as_string(hide_password=False)
            (config / "audre.toml").write_text(f"[database]\nurl = {json.dumps(destination_url)}\n")
            assert (
                Application().run(
                    [
                        "import",
                        str(archive),
                        "--config-dir",
                        str(config),
                        "--force" if replace else "--yes",
                        "--non-interactive",
                        "--json",
                    ]
                )
                == 0
            )
            assert ArchiveFixture.rows(target) == expected
            with target.read() as session:
                assert session.scalar(select(func.count()).select_from(EventRow)) == int(full)
                assert session.scalar(select(func.count()).select_from(UserRow)) == int(full)
            assert ServerDatabase.event(target) > (100 if full else 0)
            fixture = TrackingFixture(target, community="after_restore")
            fixture.publish(fixture.collection())
            assert len(ArchiveFixture.rows(target)["records"]) == 4
    finally:
        sqlite.close()


@pytest.mark.live
@pytest.mark.parametrize("revision", ["0006", "0011"])
def test_replace_and_upgrade_server_destination(
    database: Database, tmp_path: Path, revision: str
) -> None:
    """Clear reflected server schemas and migrate before restoring typed data."""
    url = os.environ.get("AUDRE_TEST_BACKUP_DATABASE_URL")
    if not url:
        pytest.skip("Set AUDRE_TEST_BACKUP_DATABASE_URL to a disposable test server")
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    archive = tmp_path / "upgrade-server.tar.gz"
    BackupService(database).create(archive)
    with ServerDatabase.create(url, revision) as target:
        with target.transaction() as session:
            session.add(EntityRow(name="obsolete"))
        assert ImportService(target).execute(archive, lambda _: True) is not None
        assert ArchiveFixture.rows(target) == ArchiveFixture.rows(database)


@pytest.mark.live
def test_server_schema_upgrade_excludes_competing_migrators() -> None:
    """Server advisory ownership survives transaction boundaries and is released after use."""
    url = os.environ.get("AUDRE_TEST_BACKUP_DATABASE_URL")
    if not url:
        pytest.skip("Set AUDRE_TEST_BACKUP_DATABASE_URL to a disposable test server")
    with ServerDatabase.create(url, "0007") as database:
        with database.transaction() as session:
            session.add(EntityRow(name="retained"))
        schema = DatabaseSchema(database)
        assert schema.status().state == "upgrade_required"
        with database.engine.connect() as connection, schema.ownership(connection):
            with pytest.raises(OwnershipUnavailable, match="already running"):
                schema.upgrade()
            connection.commit()
            with pytest.raises(OwnershipUnavailable):
                schema.upgrade()
        assert schema.upgrade().migrations
        assert schema.status().state == "current"
        assert schema.upgrade().migrations == []
        with database.read() as session:
            assert session.get(EntityRow, "retained") is not None
