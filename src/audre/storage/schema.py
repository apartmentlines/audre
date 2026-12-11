"""Inspect schema compatibility and apply explicitly requested, serialized migrations."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from alembic import command
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from audre.domain.contracts import Contract
from audre.domain.errors import ConfigurationError
from audre.storage.locks import FileLease, OwnershipUnavailable

if TYPE_CHECKING:
    from audre.storage.database import Database


class AppliedMigration(Contract):
    """Identify a packaged migration and its purpose."""

    revision: str
    description: str


class DatabaseUpdate(Contract):
    """Report the schema boundary and migrations completed by an explicit request."""

    previous_revisions: list[str]
    current_revisions: list[str]
    migrations: list[AppliedMigration]


class SchemaStatus(Contract):
    """Describe compatibility without changing the database."""

    state: Literal["current", "upgrade_required", "uninitialized", "incompatible"]
    current_revisions: list[str]
    required_revisions: list[str]
    pending_migrations: list[AppliedMigration]
    message: str


class DatabaseSchema:
    """Keep bootstrap, inspection, startup validation and explicit upgrades on one path."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database
        self.scripts: ScriptDirectory = ScriptDirectory.from_config(database.migration_config())

    def sqlite_path(self) -> Path | None:
        """Identify durable SQLite storage before connecting can create a file."""
        url = self.database.engine.url
        if url.get_backend_name() != "sqlite" or url.database in (None, "", ":memory:"):
            return None
        return Path(url.database)

    def status(self) -> SchemaStatus:
        """Read migration metadata, leaving missing SQLite storage absent."""
        path = self.sqlite_path()
        if path is not None and not path.exists():
            return self.describe([], blank=True)
        try:
            with self.database.engine.connect() as connection:
                return self.inspect(connection)
        except SQLAlchemyError as exc:
            raise ConfigurationError(
                "Database unavailable; check database configuration and access"
            ) from exc

    def inspect(self, connection: Connection) -> SchemaStatus:
        """Distinguish empty storage from a schema without trustworthy migration metadata."""
        current = list(MigrationContext.configure(connection).get_current_heads())
        blank = not current and not (
            set(inspect(connection).get_table_names()) - {"alembic_version"}
        )
        return self.describe(current, blank=blank)

    def describe(self, current: list[str], *, blank: bool) -> SchemaStatus:
        """Build an actionable status using only revisions packaged with this installation."""
        required = sorted(self.scripts.get_heads())
        current = sorted(current)
        known = {revision.revision for revision in self.scripts.walk_revisions()}
        pending: list[AppliedMigration] = []
        if current == required:
            state = "current"
            message = f"Database schema is current (revision {', '.join(current)})."
        elif not current and not blank:
            state = "incompatible"
            message = (
                "Database has no migration revision recorded; initialization cannot be verified. "
                + "Restore valid migration metadata or select an empty database; no changes were made."
            )
        elif not set(current) <= known or len(current) > 1:
            state = "incompatible"
            message = (
                f"Database revision {', '.join(current)} is not recognized by this Audre version "
                + f"(required: {', '.join(required)}). Use an Audre version that supports this database"
            )
        else:
            pending = [
                AppliedMigration(revision=revision.revision, description=revision.doc)
                for revision in reversed(
                    list(self.scripts.iterate_revisions(tuple(required), tuple(current)))
                )
            ]
            state = "upgrade_required" if current else "uninitialized"
            message = (
                f"Database upgrade required (current revision: {', '.join(current)}; "
                + f"required: {', '.join(required)}). "
                if current
                else "Database is not initialized. "
            ) + "Run audre db upgrade with the same directory flags."
        return SchemaStatus(
            state=state,
            current_revisions=current,
            required_revisions=required,
            pending_migrations=pending,
            message=message,
        )

    def require_current(self) -> None:
        """Fail before opening runtime services or recording events when schema work is needed."""
        status = self.status()
        if status.state != "current":
            raise ConfigurationError(status.message)

    def prepare_sqlite(self) -> None:
        """Create explicitly requested SQLite storage privately before driver access."""
        path = self.sqlite_path()
        if path is None:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if not path.is_file():
                raise ConfigurationError(f"{path}: expected a database file") from None
        else:
            os.close(descriptor)

    @contextmanager
    def ownership(self, connection: Connection) -> Generator[None]:
        """Exclude competing migrations with locks that survive server DDL commits."""
        dialect = connection.dialect.name
        if dialect == "sqlite":
            path = self.sqlite_path()
            if path is None:
                yield
            else:
                with FileLease(path, existing_file=True):
                    yield
            return
        if dialect not in {"postgresql", "mysql", "mariadb"}:
            raise ConfigurationError(
                f"Schema upgrades are unsupported for database dialect {dialect}"
            )
        database_name = connection.scalar(
            text("SELECT current_database()" if dialect == "postgresql" else "SELECT DATABASE()")
        )
        digest = hashlib.sha256(f"audre:schema:{database_name}".encode()).digest()
        key = int.from_bytes(digest[:8], signed=True) if dialect == "postgresql" else digest.hex()
        acquire = (
            "SELECT pg_try_advisory_lock(:key)"
            if dialect == "postgresql"
            else "SELECT GET_LOCK(:key, 0)"
        )
        release = (
            "SELECT pg_advisory_unlock(:key)"
            if dialect == "postgresql"
            else "SELECT RELEASE_LOCK(:key)"
        )
        acquired = connection.scalar(text(acquire), {"key": key})
        connection.commit()
        if not acquired:
            raise OwnershipUnavailable("Database schema upgrade is already running")
        try:
            yield
        finally:
            connection.execute(text(release), {"key": key})
            connection.commit()

    def upgrade(self, *, bootstrap: bool = False) -> DatabaseUpdate:
        """Apply pending revisions without prompting; bootstrap only permits empty/current storage."""
        self.prepare_sqlite()
        try:
            with self.database.engine.connect().execution_options(audre_write=True) as connection:
                with self.ownership(connection), connection.begin():
                    before = self.inspect(connection)
                    if before.state == "incompatible" or (
                        bootstrap and before.state == "upgrade_required"
                    ):
                        raise ConfigurationError(before.message)
                    if before.pending_migrations:
                        config = self.database.migration_config()
                        config.attributes["connection"] = connection
                        command.upgrade(config, "head")
                    return DatabaseUpdate(
                        previous_revisions=before.current_revisions,
                        current_revisions=list(
                            MigrationContext.configure(connection).get_current_heads()
                        ),
                        migrations=before.pending_migrations,
                    )
        except SQLAlchemyError as exc:
            raise ConfigurationError(
                "Database schema upgrade failed; check database access and run audre db status. "
                + "Server schema changes may already have committed."
            ) from exc
