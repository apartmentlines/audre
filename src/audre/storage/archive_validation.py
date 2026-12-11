"""Validate archive relationships with disposable, content-free SQLite key indexes."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO

from sqlalchemy import (
    Column,
    ForeignKeyConstraint,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.engine import Connection, URL
from sqlalchemy.exc import IntegrityError

from audre.domain.errors import ConfigurationError
from audre.storage.archive import ArchiveManifest, TableArchive


class ArchiveValidation:
    """Check uniqueness and foreign keys without retaining extracted payloads in memory."""

    def __init__(self) -> None:
        self.metadata: MetaData = self.key_metadata()
        self.event_high_water: int = 0

    @staticmethod
    def key_metadata() -> MetaData:
        """Copy only relational key columns and their portable constraints."""
        metadata = MetaData()
        for source in TableArchive.tables(True):
            constraints = [
                constraint
                for constraint in source.constraints
                if isinstance(
                    constraint, (PrimaryKeyConstraint, UniqueConstraint, ForeignKeyConstraint)
                )
            ]
            names = {column.name for constraint in constraints for column in constraint.columns}
            target = Table(
                source.name,
                metadata,
                *(
                    Column(column.name, column.type, nullable=column.nullable)
                    for column in source.columns
                    if column.name in names
                ),
            )
            for constraint in constraints:
                columns = list(constraint.columns.keys())
                if isinstance(constraint, ForeignKeyConstraint):
                    target.append_constraint(
                        ForeignKeyConstraint(
                            columns,
                            [element.target_fullname for element in constraint.elements],
                            deferrable=True,
                            initially="DEFERRED",
                        )
                    )
                elif isinstance(constraint, PrimaryKeyConstraint):
                    target.append_constraint(PrimaryKeyConstraint(*columns))
                else:
                    target.append_constraint(UniqueConstraint(*columns))
        return metadata

    def inspect(self, stream: BinaryIO) -> ArchiveManifest:
        """Validate all bytes and relationships before requesting permission to import."""
        with TemporaryDirectory(prefix="audre-import-check-") as directory:
            engine = create_engine(
                URL.create("sqlite", database=str(Path(directory) / "keys.sqlite3"))
            )
            try:
                with engine.begin() as connection:
                    connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                    connection.exec_driver_sql("PRAGMA cache_size=-2048")
                    self.metadata.create_all(connection)
                    manifest = TableArchive.read(
                        stream, lambda table, rows: self.keys(connection, table, rows)
                    )
                    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                        raise ConfigurationError("Archive contains broken table relationships")
                if manifest.scope == "full":
                    for name in ("maintenance_guard", "event_stream", "search_index"):
                        if manifest.tables[name].rows != 1:
                            raise ConfigurationError(f"Archive requires one {name} row")
                return manifest
            except IntegrityError as exc:
                raise ConfigurationError(
                    "Archive contains duplicate keys or broken relationships"
                ) from exc
            finally:
                engine.dispose()

    def keys(self, connection: Connection, table: Table, rows: list[dict[str, Any]]) -> None:
        """Insert bounded key batches and capture the retained event allocation boundary."""
        target = self.metadata.tables[table.name]
        if table.name in {"maintenance_guard", "event_stream", "search_index"}:
            if any(row["id"] != 1 for row in rows):
                raise ConfigurationError(f"Invalid singleton in {table.name}")
        if table.name == "event_stream":
            if rows[0]["high_water"] < 0:
                raise ConfigurationError("Invalid event high-water mark")
            self.event_high_water = max(self.event_high_water, rows[0]["high_water"])
        if table.name in {"events", "event_gaps"}:
            column = "id" if table.name == "events" else "last_id"
            self.event_high_water = max(self.event_high_water, *(row[column] for row in rows))
        connection.execute(
            target.insert(), [{name: row[name] for name in target.columns.keys()} for row in rows]
        )
