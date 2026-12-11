"""Restore verified portable archives into empty databases after explicit confirmation."""

from __future__ import annotations

import base64
import logging
import os
import secrets
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

from sqlalchemy import Table, bindparam, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from audre.domain.contracts import Outcome
from audre.domain.errors import ConfigurationError
from audre.storage.archive import ArchiveManifest, TableArchive
from audre.storage.archive_validation import ArchiveValidation
from audre.storage.backup import ArchiveDatabase
from audre.storage.database import Database
from audre.storage.tables import Base


@dataclass(frozen=True)
class ImportPreview:
    """Describe the exact verified archive and credential-free destination for approval."""

    path: Path
    destination: str
    manifest: ArchiveManifest


class ImportService:
    """Separate read-only preflight from confirmed schema creation and transactional loading."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database
        self.target: ArchiveDatabase = ArchiveDatabase(database)

    def execute(
        self, path: Path, confirm: Callable[[ImportPreview], bool]
    ) -> ArchiveManifest | None:
        """Validate, preview, confirm, recheck and restore an archive.

        :param path: Existing compressed archive; its open descriptor is retained throughout.
        :param confirm: Explicit approval callback called after preflight succeeds.
        :return: Restored manifest, or None when confirmation is declined.
        """
        self.target.backend()
        with path.open("rb") as stream:
            validation = ArchiveValidation()
            manifest = validation.inspect(stream)
            if manifest.schema_revision != self.target.head():
                raise ConfigurationError(
                    "Archive schema revision does not match this AUDRE version"
                )
            self.target.destination()
            url = self.database.engine.url
            query = {
                key: value
                for key, value in url.query.items()
                if key in {"host", "port", "unix_socket"}
            }
            destination = url.set(password=None, query=query).render_as_string(hide_password=True)
            if not confirm(ImportPreview(path.absolute(), destination, manifest)):
                return None
            self.target.destination()
            self.prepare_schema(validation.event_high_water)
            try:
                with self.transaction() as session:
                    self.lock(session)
                    self.target.schema(session)
                    self.target.empty(session)
                    self.load(stream, session, manifest)
                    self.reconcile(session, validation.event_high_water)
            except SQLAlchemyError as exc:
                raise ConfigurationError(
                    "Import failed; data loading was rolled back. Check destination constraints and availability"
                ) from exc
        return manifest

    @contextmanager
    def transaction(self) -> Generator[Session]:
        """Restore without live event notification; use serializable MySQL gap locks."""
        with self.database.engine.connect().execution_options(audre_write=True) as connection:
            if self.database.engine.dialect.name in {"mysql", "mariadb"}:
                connection = connection.execution_options(isolation_level="SERIALIZABLE")
            with Session(connection) as session, session.begin():
                yield session

    def prepare_schema(self, event_high_water: int) -> None:
        """Create missing schema only after approval; server DDL may commit independently."""
        if self.target.missing_sqlite():
            path = Path(self.database.engine.url.database or "")
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
        with self.database.read() as session:
            initialized = self.target.schema(session, allow_blank=True)
        if not initialized:
            self.database.upgrade()
        if self.database.engine.dialect.name in {"mysql", "mariadb"} and event_high_water:
            with self.database.engine.begin() as connection:
                connection.exec_driver_sql(
                    f"ALTER TABLE events AUTO_INCREMENT = {event_high_water + 1}"
                )

    def lock(self, session: Session) -> None:
        """Protect the empty check and data load against concurrent database writers."""
        dialect = self.database.engine.dialect.name
        tables = TableArchive.tables(True)
        if dialect == "postgresql":
            names = ", ".join(
                self.database.engine.dialect.identifier_preparer.quote(table.name)
                for table in tables
            )
            session.execute(
                text(f"LOCK TABLE {names}, alembic_version IN ACCESS EXCLUSIVE MODE NOWAIT")
            )
        elif dialect in {"mysql", "mariadb"}:
            for table in tables:
                session.execute(select(table).with_for_update(nowait=True)).close()

    @staticmethod
    def load(stream: BinaryIO, session: Session, manifest: ArchiveManifest) -> None:
        """Load dependency order, then restore self-referencing record parents in a second pass."""

        def insert(table: Table, rows: list[dict[str, Any]]) -> None:
            """Keep new installation identities and defer record parent constraints."""
            if table.name in ArchiveDatabase.SEEDS or table.name == "search_records":
                return
            if table.name == "records":
                rows = [row | {"parent_id": None} for row in rows]
            session.execute(table.insert(), rows)
            logging.getLogger(__name__).debug("Imported %s rows into %s", len(rows), table.name)

        if TableArchive.read(stream, insert) != manifest:
            raise ConfigurationError("Archive changed after validation; import rolled back")

        def parents(table: Table, rows: list[dict[str, Any]]) -> None:
            """Restore arbitrary parent ordering without disabling destination foreign keys."""
            if table.name != "records":
                return
            values = [
                {"record_identifier": row["id"], "parent_identifier": row["parent_id"]}
                for row in rows
                if row["parent_id"] is not None
            ]
            if values:
                session.execute(
                    table.update()
                    .where(table.c.id == bindparam("record_identifier"))
                    .values(parent_id=bindparam("parent_identifier")),
                    values,
                )

        if TableArchive.read(stream, parents) != manifest:
            raise ConfigurationError("Archive changed after validation; import rolled back")

    def reconcile(self, session: Session, event_high_water: int) -> None:
        """Retain historical data while replacing runtime ownership and external index state."""
        tables = Base.metadata.tables
        now = datetime.now(UTC)
        for name in ("runs", "attempts"):
            table = tables[name]
            session.execute(
                table.update()
                .where(
                    table.c.outcome.in_(
                        [str(outcome) for outcome in Outcome if not outcome.terminal]
                    )
                )
                .values(outcome=str(Outcome.INTERRUPTED), finished_at=now)
            )
        session.execute(
            tables["artifacts"]
            .update()
            .values(active=False)
            .where(tables["artifacts"].c.active.is_(True))
        )
        session.execute(
            tables["artifacts"]
            .update()
            .where(tables["artifacts"].c.availability == "available")
            .values(availability="unavailable")
        )
        session.execute(
            tables["search_index"]
            .update()
            .values(
                uid=f"audre_{uuid4().hex}",
                endpoint=None,
                task_id=None,
                task_stamp=None,
                action=None,
                submitted={},
            )
        )
        maximum = session.scalar(select(func.max(tables["events"].c.id))) or 0
        event_high_water = max(event_high_water, maximum)
        session.execute(
            tables["event_stream"]
            .update()
            .values(
                generation=str(uuid4()),
                high_water=event_high_water,
                cursor_key=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
            )
        )
        self.sequences(session, event_high_water)

    def sequences(self, session: Session, event_high_water: int) -> None:
        """Advance generated identifiers without committing the data-load transaction."""
        dialect = self.database.engine.dialect.name
        if dialect == "postgresql":
            for table in TableArchive.tables(True):
                column = table.autoincrement_column
                if column is None:
                    continue
                sequence = session.scalar(
                    text("SELECT pg_get_serial_sequence(:table, :column)"),
                    {
                        "table": table.name,
                        "column": column.name,
                    },
                )
                if sequence is None:
                    continue
                maximum = session.scalar(select(func.max(column))) or 0
                if table.name == "events":
                    maximum = max(maximum, event_high_water)
                session.execute(
                    text("SELECT setval(CAST(:sequence AS regclass), :value, :called)"),
                    {
                        "sequence": sequence,
                        "value": max(maximum, 1),
                        "called": maximum > 0,
                    },
                )
        elif dialect == "sqlite" and event_high_water:
            present = session.scalar(text("SELECT seq FROM sqlite_sequence WHERE name = 'events'"))
            session.execute(
                text("UPDATE sqlite_sequence SET seq = :maximum WHERE name = 'events'"),
                {"maximum": event_high_water},
            )
            if present is None:
                session.execute(
                    text("INSERT INTO sqlite_sequence(name, seq) VALUES ('events', :maximum)"),
                    {
                        "maximum": event_high_water,
                    },
                )
