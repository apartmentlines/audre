"""Enforce resource ownership across processes without stale PID-file guesses."""

from __future__ import annotations

from collections.abc import Generator

import hashlib
import os
import time
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from tempfile import gettempdir
from threading import Event as Cancellation
from typing import BinaryIO

import portalocker
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.storage.database import Database
from audre.storage.tables import MaintenanceGuardRow


class OwnershipUnavailable(AudreError):
    """A live owner already holds the requested resource."""


class FileLease:
    """Use an OS-backed shared or exclusive lease released on process death."""

    def __init__(self, path: Path, *, existing_file: bool = False, shared: bool = False) -> None:
        self.path: Path = path.resolve()
        self.existing_file: bool = existing_file
        self.shared: bool = shared
        self.stream: BinaryIO | None = None

    def acquire(self, timeout: float = 0, cancellation: Cancellation | None = None) -> None:
        """Wait only when explicitly requested; never unlink a live lock's inode."""
        if self.stream is not None:
            raise AudreError("This lease is already held")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.existing_file:
            stream = self.path.open("rb")
        else:
            descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            stream = os.fdopen(descriptor, "r+b")
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancellation is not None and cancellation.is_set():
                    raise AudreError("Ownership wait cancelled", ErrorCategory.CANCELLATION)
                try:
                    mode = portalocker.LOCK_SH if self.shared else portalocker.LOCK_EX
                    portalocker.lock(stream, mode | portalocker.LOCK_NB)
                    self.stream = stream
                    return
                except portalocker.exceptions.LockException as exc:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise OwnershipUnavailable(f"Resource already owned: {self.path}") from exc
                    self.wait(min(remaining, 0.05), cancellation)
        except BaseException:
            stream.close()
            raise

    @staticmethod
    def wait(seconds: float, cancellation: Cancellation | None) -> None:
        """Make bounded contention waits interruptible."""
        if cancellation is not None:
            cancellation.wait(seconds)
        else:
            time.sleep(seconds)

    def release(self) -> None:
        """Release ownership without deleting the stable lock file."""
        if self.stream is not None:
            try:
                portalocker.unlock(self.stream)
            finally:
                self.stream.close()
                self.stream = None

    def __enter__(self) -> FileLease:
        """Acquire immediately when used as a context manager."""
        self.acquire()
        return self

    def __exit__(self, *args: object) -> None:
        """Release the lease on every context exit."""
        self.release()


class Ownership:
    """Separate profile, browser and database-publication ownership boundaries."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    @contextmanager
    def collection(self, *, cleanup: bool = False) -> Generator[None]:
        """Exclude maintenance for the whole run while permitting concurrent collectors.

        SQLite aliases share a device/inode-keyed OS lease separate from publication.
        Server databases hold a shared or exclusive lock on a dedicated singleton row.
        All locks are released automatically when the owning process/connection dies.
        """
        message = (
            "Diagnostic cleanup unavailable: a collection or cleanup is active"
            if cleanup
            else "Collection unavailable: diagnostic cleanup is active"
        )
        if self.database.engine.dialect.name == "sqlite":
            path = self.database.engine.url.database
            if path in (None, "", ":memory:"):
                raise ConfigurationError("Collection ownership requires durable database storage")
            stat = Path(path).stat()
            lease = FileLease(
                Path(gettempdir()) / "audre-maintenance" / f"{stat.st_dev}-{stat.st_ino}.lock",
                shared=not cleanup,
            )
            try:
                lease.acquire()
            except OwnershipUnavailable as exc:
                raise OwnershipUnavailable(message) from exc
            try:
                yield
            finally:
                lease.release()
        else:
            statement = (
                select(MaintenanceGuardRow.id)
                .where(MaintenanceGuardRow.id == 1)
                .with_for_update(read=not cleanup, nowait=True)
            )
            with self.database.engine.connect() as connection, connection.begin():
                try:
                    present = connection.scalar(statement)
                except OperationalError as exc:
                    code = getattr(exc.orig, "sqlstate", getattr(exc.orig, "pgcode", None))
                    arguments = exc.orig.args if exc.orig is not None else ()
                    if code == "55P03" or (arguments and arguments[0] in {1205, 3572}):
                        raise OwnershipUnavailable(message) from exc
                    raise
                if present is None:
                    raise ConfigurationError("Maintenance schema missing; run audre db status")
                yield

    @contextmanager
    def profile(self, profile_path: Path) -> Generator[None]:
        """Decline an overlapping resolved profile immediately, regardless of cache overrides."""
        resolved = profile_path.resolve()
        lease = FileLease(resolved.parent / ".ownership" / f"{resolved.name}.lock")
        try:
            lease.acquire()
        except OwnershipUnavailable as exc:
            raise OwnershipUnavailable("profile already running") from exc
        try:
            yield
        finally:
            lease.release()

    @contextmanager
    def browser(self, storage_directory: Path) -> Generator[None]:
        """Own the actual persistent browser directory across processes and aliases."""
        lease = FileLease(storage_directory.resolve() / ".audre-owner.lock")
        try:
            lease.acquire()
        except OwnershipUnavailable as exc:
            raise OwnershipUnavailable("browser storage already owned") from exc
        try:
            yield
        finally:
            lease.release()

    @contextmanager
    def search(self, namespace: str, timeout: float = 2) -> Generator[None]:
        """Serialize index writers independently of short publication transactions."""
        if self.database.engine.dialect.name == "sqlite":
            key = hashlib.sha256(namespace.encode()).hexdigest()
            owner = hashlib.sha256(str(Path.home()).encode()).hexdigest()[:16]
            lease = FileLease(Path(gettempdir()) / f"audre-search-{owner}" / f"{key}.lock")
            lease.acquire(timeout)
            try:
                yield
            finally:
                lease.release()
        else:
            with self._server_entities([f"__search__:{namespace}"], timeout, None, ordered=False):
                yield

    @contextmanager
    def publication(
        self, entities: Sequence[str], timeout: float = 30, cancellation: Cancellation | None = None
    ) -> Generator[None]:
        """Acquire all entity ownership before opening the publication transaction.

        SQLite serializes writers with a lease on the database inode itself,
        preventing path, symlink and hard-link aliases from bypassing ownership.
        Server dialects use sorted session advisory locks on dedicated connections.
        """
        names = sorted(set(entities))
        if self.database.engine.dialect.name == "sqlite":
            database_path = self.database.engine.url.database
            if database_path in (None, "", ":memory:"):
                raise AudreError("Publication requires durable database storage")
            lease = FileLease(Path(database_path), existing_file=True)
            lease.acquire(timeout, cancellation)
            try:
                yield
            finally:
                lease.release()
        else:
            with self._server_entities(names, timeout, cancellation):
                yield

    @contextmanager
    def _server_entities(
        self,
        names: list[str],
        timeout: float,
        cancellation: Cancellation | None,
        *,
        ordered: bool = True,
    ) -> Generator[None]:
        """Isolate PostgreSQL/MariaDB advisory SQL pending production-dialect verification."""
        dialect = self.database.engine.dialect.name
        if dialect not in {"postgresql", "mysql", "mariadb"}:
            raise AudreError(f"Entity ownership is unsupported for dialect {dialect}")
        acquired: list[int | str] = []
        deadline = time.monotonic() + timeout
        with self.database.engine.connect() as connection:
            try:
                for name in (["__publication_order__", *names] if ordered else names):
                    digest = hashlib.sha256(f"audre:entity:{name}".encode()).digest()
                    key: int | str = (
                        int.from_bytes(digest[:8], signed=True)
                        if dialect == "postgresql"
                        else digest.hex()
                    )
                    query = (
                        "SELECT pg_try_advisory_lock(:key)"
                        if dialect == "postgresql"
                        else "SELECT GET_LOCK(:key, 0)"
                    )
                    while True:
                        if cancellation is not None and cancellation.is_set():
                            raise AudreError("Ownership wait cancelled", ErrorCategory.CANCELLATION)
                        if connection.scalar(text(query), {"key": key}):
                            acquired.append(key)
                            break
                        if time.monotonic() >= deadline:
                            raise OwnershipUnavailable(f"Entity publication already owned: {name}")
                        FileLease.wait(0.05, cancellation)
                yield
            finally:
                for key in reversed(acquired):
                    query = (
                        "SELECT pg_advisory_unlock(:key)"
                        if dialect == "postgresql"
                        else "SELECT RELEASE_LOCK(:key)"
                    )
                    connection.execute(text(query), {"key": key})
