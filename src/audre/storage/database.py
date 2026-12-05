"""Own short-lived database sessions and apply packaged Alembic migrations."""

from __future__ import annotations

from collections.abc import Generator

import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager, nullcontext
from importlib.resources import files
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, create_engine, event
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import ConnectionPoolEntry

if TYPE_CHECKING:
    from audre.diagnostics.notifications import EventNotifications


class Database:
    """Share an engine across services while giving every operation its own session."""

    SQLITE_BUSY_TIMEOUT_MS: int = 60_000

    def __init__(self, url: str | URL) -> None:
        self.engine: Engine = create_engine(url, hide_parameters=True)
        self.observe_transaction: Callable[[], AbstractContextManager[None]] | None = None
        self.event_notifications: EventNotifications | None = None
        self._notification_lock: Lock = Lock()
        if self.engine.dialect.name == "sqlite":
            event.listen(self.engine, "connect", self._configure_sqlite)
            event.listen(self.engine, "begin", self._begin_sqlite)

    @staticmethod
    def _configure_sqlite(connection: sqlite3.Connection, entry: ConnectionPoolEntry) -> None:
        """Enable WAL, constraints and bounded contention on every SQLite connection."""
        del entry
        connection.isolation_level = None
        cursor = connection.cursor()
        try:
            cursor.execute(f"PRAGMA busy_timeout={Database.SQLITE_BUSY_TIMEOUT_MS}")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    @staticmethod
    def _begin_sqlite(connection: Connection) -> None:
        """Make multi-query reads real snapshots despite sqlite3 legacy transaction mode."""
        connection.exec_driver_sql(
            "BEGIN IMMEDIATE" if connection.get_execution_options().get("audre_write") else "BEGIN"
        )

    @contextmanager
    def transaction(self) -> Generator[Session]:
        """Commit successful short work and rollback failures in a private session."""
        observation = self.observe_transaction() if self.observe_transaction else nullcontext()
        with observation:
            with self.engine.connect().execution_options(audre_write=True) as connection:
                with Session(connection, expire_on_commit=False) as session, session.begin():
                    yield session

    def enable_event_notifications(self) -> None:
        """Install lazy registration before writes without requiring a service for reads."""
        if self.observe_transaction is None:
            self.observe_transaction = self._observe_events

    def _observe_events(self) -> AbstractContextManager[None]:
        """Create the installation-specific notifier only on the first actual write."""
        from audre.diagnostics.notifications import EventNotifications

        with self._notification_lock:
            if self.event_notifications is None:
                self.event_notifications = EventNotifications(self)
            return self.event_notifications.transaction()

    @contextmanager
    def read(self) -> Generator[Session]:
        """Close read transactions before any long-running browser/model work."""
        with self.engine.connect() as connection:
            if self.engine.dialect.name in {"postgresql", "mysql", "mariadb"}:
                connection = connection.execution_options(isolation_level="REPEATABLE READ")
            with Session(connection) as session:
                yield session

    def migration_config(self) -> Config:
        """Locate migration resources from the installed package, independent of cwd."""
        config = Config()
        config.set_main_option(
            "script_location", str(files("audre.storage").joinpath("migrations"))
        )
        return config

    def upgrade(self) -> None:
        """Apply schema changes exclusively through Alembic migrations."""
        with self.engine.begin() as connection:
            config = self.migration_config()
            config.attributes["connection"] = connection
            command.upgrade(config, "head")

    def close(self) -> None:
        """Release pooled connections when the owning service shuts down."""
        if self.event_notifications is not None:
            self.event_notifications.close()
            self.event_notifications = None
        self.engine.dispose()

    def cursor_identity(self) -> str:
        """Bind stateless query positions to this database without including credentials."""
        url = self.engine.url
        if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
            url = url.set(database=str(Path(url.database or "").resolve()))
        return url.render_as_string(hide_password=True)
