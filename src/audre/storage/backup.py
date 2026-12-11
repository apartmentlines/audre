"""Create atomic database archives and inspect compatible empty destinations."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO, cast

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from audre.domain.errors import ConfigurationError
from audre.storage.archive import ArchiveManifest, TableArchive
from audre.storage.database import Database
from audre.storage.tables import Base


class ArchiveDatabase:
    """Enforce backend, migration, and destination contracts without implicit migration."""

    SEEDS: frozenset[str] = frozenset({"maintenance_guard", "event_stream", "search_index"})

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    def backend(self) -> None:
        """Limit guarantees to the engines with implemented snapshot and restore behavior."""
        if self.database.engine.dialect.name not in {"sqlite", "postgresql", "mysql", "mariadb"}:
            raise ConfigurationError("Backup/import supports SQLite, PostgreSQL, MySQL and MariaDB")

    def head(self) -> str:
        """Identify the single schema revision understood by this installed AUDRE."""
        revision = ScriptDirectory.from_config(self.database.migration_config()).get_current_head()
        if revision is None:
            raise ConfigurationError("AUDRE migration head is missing")
        return revision

    def schema(self, session: Session, *, allow_blank: bool = False) -> bool:
        """Reject partial, unrelated or mismatched schemas; report a completely blank database."""
        connection = session.connection()
        names = set(inspect(connection).get_table_names())
        if allow_blank and not names:
            return False
        if names != set(Base.metadata.tables) | {"alembic_version"}:
            raise ConfigurationError("Database schema differs from AUDRE; use a matching schema")
        revisions = MigrationContext.configure(connection).get_current_heads()
        if revisions != (self.head(),):
            raise ConfigurationError(
                "Database schema revision does not match this AUDRE version; run audre init"
            )
        if connection.dialect.name in {"mysql", "mariadb"}:
            engines = session.execute(
                text(
                    "SELECT ENGINE FROM information_schema.TABLES "
                    + "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'"
                )
            ).scalars()
            if any(str(engine).lower() != "innodb" for engine in engines):
                raise ConfigurationError("Backup/import requires transactional InnoDB tables")
        return True

    def empty(self, session: Session) -> None:
        """Permit migration seed rows, but refuse all user or operational content."""
        for table in Base.metadata.sorted_tables:
            if table.name not in self.SEEDS:
                if session.execute(select(table).limit(1)).first() is not None:
                    raise ConfigurationError(f"Import requires an empty database: {table.name}")
                continue
            rows = session.execute(select(table)).mappings().all()
            valid = len(rows) == 1 and rows[0]["id"] == 1
            if valid and table.name == "event_stream":
                valid = rows[0]["high_water"] == 0
            if valid and table.name == "search_index":
                valid = (
                    all(
                        rows[0][key] is None
                        for key in ("endpoint", "task_id", "task_stamp", "action")
                    )
                    and rows[0]["submitted"] == {}
                )
            if not valid:
                raise ConfigurationError(f"Import requires an empty database: {table.name}")

    def missing_sqlite(self) -> bool:
        """Check a file destination without letting SQLite create it before confirmation."""
        url = self.database.engine.url
        return (
            url.get_backend_name() == "sqlite"
            and url.database not in (None, "", ":memory:")
            and not Path(url.database or "").exists()
        )

    def destination(self) -> None:
        """Inspect the target without creating missing SQLite files or schema."""
        self.backend()
        if self.missing_sqlite():
            return
        with self.database.read() as session:
            if self.schema(session, allow_blank=True):
                self.empty(session)


class BackupService:
    """Publish a complete compressed archive only after its snapshot export succeeds."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    @staticmethod
    def output_path(output: Path | None, cwd: Path) -> Path:
        """Use the exact requested filename, or a local timestamp in the working directory."""
        path = output or Path(f"{datetime.now().astimezone():%Y%m%dT%H%M%S}-audre-backup.tar.gz")
        path = path.expanduser()
        return path if path.is_absolute() else cwd / path

    def create(self, output: Path, *, full: bool = False, force: bool = False) -> ArchiveManifest:
        """Write privately alongside the destination, then publish with no-clobber semantics.

        :param output: Complete output filename, including any desired extension.
        :param full: Include all AUDRE database tables.
        :param force: Atomically replace an existing regular file.
        :return: The completed archive manifest.
        """
        database = ArchiveDatabase(self.database)
        database.backend()
        if database.missing_sqlite():
            raise ConfigurationError("Source database does not exist; run audre init")
        self.check_output(output, force=force)
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(
                prefix=".audre-backup-", dir=output.parent, delete=False
            ) as file:
                temporary = Path(file.name)
                with self.database.read() as session:
                    database.schema(session)
                    manifest = TableArchive.write(
                        cast(BinaryIO, file.file), session, database.head(), full=full
                    )
                file.flush()
                os.fsync(file.fileno())
            self.check_output(output, force=force)
            if force:
                os.replace(temporary, output)
            else:
                try:
                    os.link(temporary, output)
                except FileExistsError as exc:
                    raise ConfigurationError(
                        "Backup output exists; use --force to replace it"
                    ) from exc
            return manifest
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def check_output(self, output: Path, *, force: bool) -> None:
        """Prevent accidental replacement of the live SQLite database or its journal files."""
        url = self.database.engine.url
        if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
            source = Path(url.database or "").resolve()
            protected = [
                source,
                Path(f"{source}-wal"),
                Path(f"{source}-shm"),
                Path(f"{source}-journal"),
            ]
            if any(
                output.resolve() == path
                or (output.exists() and path.exists() and output.samefile(path))
                for path in protected
            ):
                raise ConfigurationError("Backup output must not replace the source database")
        if output.is_symlink() or (output.exists() and not output.is_file()):
            raise ConfigurationError("Backup output must be a regular file")
        if output.exists() and not force:
            raise ConfigurationError("Backup output exists; use --force to replace it")
