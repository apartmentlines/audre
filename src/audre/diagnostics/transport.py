"""Define private local notification endpoints, bounded frames and pending-write leases."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
from typing import BinaryIO
from uuid import UUID, uuid4

import portalocker

from audre.diagnostics.stream import EventStream
from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, ConfigurationError
from audre.storage.interfaces import DatabaseSessions


class NotificationError(AudreError):
    """Report local signaling failure without leaking transport details or event data."""


@dataclass(frozen=True)
class TransportSettings:
    """Keep transport supervision independent of event discovery."""

    heartbeat_seconds: float = 1.0
    liveness_seconds: float = 5.0
    acknowledgment_seconds: float = 5.0
    recovery_seconds: float = 10.0
    idle_seconds: float = 2.0
    maximum_frame: int = 65536
    maximum_clients: int = 128
    maximum_pending: int = 128


@dataclass(frozen=True)
class NotificationEndpoint:
    """Rendezvous by OS user and SQLite inode, independent of configuration aliases."""

    directory: Path
    generation: str

    @classmethod
    def for_database(cls, database: DatabaseSessions) -> NotificationEndpoint:
        """Require a durable local SQLite file and initialized stream metadata."""
        url = database.engine.url
        if url.get_backend_name() != "sqlite" or url.database in (None, "", ":memory:"):
            raise ConfigurationError("Live event monitoring requires a local SQLite database file")
        if not hasattr(socket, "AF_UNIX") or not hasattr(os, "getuid"):
            raise ConfigurationError("Live event monitoring requires Unix-domain sockets")
        path = Path(url.database or "").resolve()
        identity = path.stat()
        digest = hashlib.sha256(f"{identity.st_dev}:{identity.st_ino}".encode()).hexdigest()[:20]
        root = Path(tempfile.gettempdir()) / f"audre-events-{os.getuid()}"
        cls.private_directory(root)
        directory = root / digest
        cls.private_directory(directory)
        cls.private_directory(directory / "pending")
        with database.read() as session:
            generation = EventStream.state(session).generation
        return cls(directory, generation)

    @staticmethod
    def private_directory(path: Path) -> None:
        """Reject symlinks and insecure preexisting directories before creating files."""
        path.mkdir(mode=0o700, parents=False, exist_ok=True)
        info = path.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise ConfigurationError(
                "Event notification directory must be private and owned by this user"
            )

    @property
    def socket_path(self) -> Path:
        """Return the endpoint within the verified private directory."""
        return self.directory / "events.sock"

    def validate_socket(self) -> None:
        """Reject an unsafe socket rather than connecting to an unexpected endpoint."""
        info = self.socket_path.lstat()
        if (
            not stat.S_ISSOCK(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ConfigurationError(
                "Event notification socket has unsafe ownership or permissions"
            )


class NotificationFrame:
    """Encode bounded line-delimited protocol metadata, never event payloads."""

    @staticmethod
    def encode(value: JsonObject, maximum: int = 65536) -> bytes:
        """Reject oversized outbound messages before touching the socket."""
        data = json.dumps(value, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        if len(data) > maximum:
            raise NotificationError("Notification frame exceeds its size limit")
        return data

    @staticmethod
    def decode(data: bytes | bytearray) -> JsonObject:
        """Reject non-object and malformed peer frames with a safe protocol error."""
        try:
            value = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            raise NotificationError("Invalid notification frame") from exc
        if not isinstance(value, dict) or not isinstance(value.get("op"), str):
            raise NotificationError("Invalid notification message")
        return value


class NotificationChannel:
    """Own one blocking socket; callers serialize request/reply exchanges."""

    def __init__(self, connection: socket.socket, settings: TransportSettings) -> None:
        self.connection: socket.socket = connection
        self.settings: TransportSettings = settings
        self.buffer: bytearray = bytearray()

    def send(self, value: JsonObject) -> None:
        """Send one complete bounded message."""
        self.connection.sendall(NotificationFrame.encode(value, self.settings.maximum_frame))

    def receive(self) -> JsonObject:
        """Block for a complete frame or fail immediately on a closed connection."""
        while b"\n" not in self.buffer:
            chunk = self.connection.recv(min(4096, self.settings.maximum_frame - len(self.buffer)))
            if not chunk:
                raise NotificationError("Event notification connection closed")
            self.buffer.extend(chunk)
            if len(self.buffer) >= self.settings.maximum_frame and b"\n" not in self.buffer:
                raise NotificationError("Notification frame exceeds its size limit")
        line, _, rest = self.buffer.partition(b"\n")
        self.buffer = bytearray(rest)
        value = NotificationFrame.decode(line)
        if value["op"] == "error":
            raise NotificationError("Event notification service rejected the request")
        return value

    def request(self, value: JsonObject) -> JsonObject:
        """Exchange one message while the owning caller holds its connection lock."""
        self.send(value)
        return self.receive()

    def close(self) -> None:
        """Wake blocked reads before releasing the file descriptor."""
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.connection.close()


class PendingWrite:
    """Keep a recoverable OS lease from registration through transaction completion.

    A restarted broker can block on this lease without polling the database. Process
    death releases it even between database commit and notification acknowledgment.
    """

    def __init__(self, endpoint: NotificationEndpoint) -> None:
        self.identifier: str = str(uuid4())
        self.path: Path = endpoint.directory / "pending" / self.identifier
        descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=endpoint.directory)
        self.stream: BinaryIO | None = os.fdopen(descriptor, "w+b")
        try:
            portalocker.lock(self.stream, portalocker.LOCK_EX)
            self.stream.write(endpoint.generation.encode("ascii"))
            self.stream.flush()
            os.replace(temporary, self.path)
        except BaseException:
            self.close()
            Path(temporary).unlink(missing_ok=True)
            raise

    def close(self) -> None:
        """Release the unique lease only after the encompassing write has ended."""
        if self.stream is not None:
            portalocker.unlock(self.stream)
            self.stream.close()
            self.stream = None

    @staticmethod
    def validate_id(identifier: object) -> str:
        """Reject path traversal and malformed transaction identifiers."""
        if not isinstance(identifier, str):
            raise NotificationError("Invalid pending transaction identifier")
        try:
            value = UUID(identifier)
        except ValueError as exc:
            raise NotificationError("Invalid pending transaction identifier") from exc
        if str(value) != identifier:
            raise NotificationError("Invalid pending transaction identifier")
        return identifier
