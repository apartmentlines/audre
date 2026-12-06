"""Rebuild SQLite after explicit cleanup while its caller retains maintenance ownership."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from sqlalchemy.exc import SQLAlchemyError

from audre.domain.contracts import Contract
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database


class CompactionResult(Contract):
    """Report logical database page bytes and any failure after deletion has committed."""

    before_bytes: int
    reusable_bytes: int
    after_bytes: int | None = None
    error: str | None = None


class SQLiteCompaction:
    """Execute VACUUM outside SQLAlchemy transactions under the caller's cleanup lease."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection]:
        """Borrow a configured driver connection without triggering SQLAlchemy's BEGIN hook."""
        connection = self.database.engine.raw_connection()
        try:
            driver = connection.driver_connection
            if not isinstance(driver, sqlite3.Connection):
                raise ConfigurationError("Diagnostic compaction requires the sqlite3 driver")
            yield driver
        finally:
            connection.close()

    def inspect(self) -> CompactionResult:
        """Read allocation without checkpointing, deleting, or rebuilding."""
        with self.connection() as driver:
            page_size = driver.execute("PRAGMA page_size").fetchone()[0]
            return CompactionResult(
                before_bytes=driver.execute("PRAGMA page_count").fetchone()[0] * page_size,
                reusable_bytes=driver.execute("PRAGMA freelist_count").fetchone()[0] * page_size,
            )

    def compact(self, result: CompactionResult) -> None:
        """Preserve deletion results when VACUUM fails; never imply committed cleanup rolled back."""
        try:
            with self.connection() as driver:
                driver.execute("VACUUM")
                page_size = driver.execute("PRAGMA page_size").fetchone()[0]
                result.after_bytes = driver.execute("PRAGMA page_count").fetchone()[0] * page_size
        except (sqlite3.Error, SQLAlchemyError) as exc:
            result.error = f"SQLite compaction failed after diagnostic deletions committed: {exc}"
