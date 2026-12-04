"""Connect durable event transactions to recoverable blocking local subscriptions."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from threading import Event as Signal, Lock, Thread
import time
from types import TracebackType

from audre.diagnostics.transport import (
    NotificationChannel,
    NotificationEndpoint,
    NotificationError,
    PendingWrite,
    TransportSettings,
)
from audre.domain.contracts import JsonObject
from audre.storage.interfaces import DatabaseSessions


class NotificationClient:
    """Start or connect to the per-installation service with bounded recovery."""

    def __init__(
        self, endpoint: NotificationEndpoint, settings: TransportSettings | None = None
    ) -> None:
        self.endpoint: NotificationEndpoint = endpoint
        self.settings: TransportSettings = settings or TransportSettings()
        self.children: list[subprocess.Popen[bytes]] = []
        self.start_lock: Lock = Lock()

    def connect(self, role: str) -> tuple[NotificationChannel, int]:
        """Register a role before a publisher writes or a subscriber takes its snapshot."""
        deadline = time.monotonic() + self.settings.recovery_seconds
        next_start = 0.0
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connection.settimeout(
                min(self.settings.acknowledgment_seconds, max(0.01, deadline - time.monotonic()))
            )
            channel = NotificationChannel(connection, self.settings)
            try:
                self.endpoint.validate_socket()
                connection.connect(str(self.endpoint.socket_path))
                reply = channel.request(
                    {
                        "op": "hello",
                        "protocol": 1,
                        "generation": self.endpoint.generation,
                        "role": role,
                    }
                )
                counter = reply.get("counter")
                if (
                    reply.get("op") != "ready"
                    or reply.get("generation") != self.endpoint.generation
                    or type(counter) is not int
                ):
                    raise NotificationError("Invalid event service handshake")
                return channel, counter
            except (OSError, NotificationError) as exc:
                channel.close()
                last_error = exc
                if time.monotonic() >= next_start:
                    self.start()
                    next_start = time.monotonic() + 0.5
                time.sleep(min(0.025, max(0, deadline - time.monotonic())))
        raise NotificationError(
            "Could not connect to the event notification service within the recovery deadline"
        ) from last_error

    def start(self) -> None:
        """Launch a credential-free broker; its lifetime lease resolves startup races."""
        with self.start_lock:
            self.children = [child for child in self.children if child.poll() is None]
            command = [
                sys.executable,
                "-m",
                "audre.diagnostics.broker",
                "--directory",
                str(self.endpoint.directory),
                "--generation",
                self.endpoint.generation,
            ]
            self.children.append(
                subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    cwd=self.endpoint.directory,
                    env={"PATH": os.defpath},
                    start_new_session=True,
                )
            )

    def subscriber(self) -> EventSubscription:
        """Create an independent reader registration."""
        return EventSubscription(self)


class EventSubscription:
    """Block only after a caller drains its committed snapshot; reconnect means re-read."""

    channel: NotificationChannel
    counter: int

    def __init__(self, client: NotificationClient) -> None:
        self.client: NotificationClient = client
        self.channel, self.counter = client.connect("subscriber")
        self.closed: bool = False

    def wait(self) -> str:
        """Wait atomically relative to the observed counter or signal reconnection."""
        try:
            self.channel.connection.settimeout(None)
            reply = self.channel.request({"op": "wait", "counter": self.counter})
            counter = reply.get("counter")
            if reply.get("op") != "changed" or type(counter) is not int:
                raise NotificationError("Invalid event subscription response")
            self.counter = counter
            return str(reply.get("reason", "changed"))
        except OSError, NotificationError:
            self.channel.close()
            if self.closed:
                raise NotificationError("Event subscription closed") from None
            self.channel, self.counter = self.client.connect("subscriber")
            return "reconnected"

    def close(self) -> None:
        """Detach this viewer and wake its waiting thread without touching collection."""
        self.closed = True
        self.channel.close()


class PublisherTransaction:
    """Bracket a database transaction with acknowledged registration and a durable OS lease."""

    def __init__(self, owner: EventNotifications) -> None:
        self.owner: EventNotifications = owner
        self.client: NotificationClient = owner.client
        self.lease: PendingWrite | None = None
        self.channel: NotificationChannel | None = None
        self.stopped: Signal = Signal()
        self.lock: Lock = Lock()
        self.worker: Thread | None = None

    def __enter__(self) -> None:
        """Register before SQLite can begin or mutate state."""
        self.owner.keep_alive()
        self.lease = PendingWrite(self.client.endpoint)
        try:
            self.reconnect()
        except BaseException:
            self.lease.close()
            raise
        self.worker = Thread(target=self.heartbeat, daemon=True)
        self.worker.start()
        return None

    def reconnect(self) -> None:
        """Re-register outstanding work after a broker restart before further messages."""
        if self.channel is not None:
            self.channel.close()
        channel, _ = self.client.connect("publisher")
        self.channel = channel
        if self.lease is not None and self.lease.stream is not None:
            self.exchange({"op": "begin", "id": self.lease.identifier})
        else:
            self.exchange({"op": "invalidate"})

    def exchange(self, message: JsonObject) -> None:
        """Require acknowledgment on the transaction's exclusively owned socket."""
        if self.channel is None:
            raise NotificationError("Publisher is not registered")
        self.channel.connection.settimeout(self.client.settings.acknowledgment_seconds)
        if self.channel.request(message).get("op") != "ack":
            raise NotificationError("Event service did not acknowledge the publisher")

    def heartbeat(self) -> None:
        """Supervise the socket independently of browser work and transaction code."""
        while not self.stopped.wait(self.client.settings.heartbeat_seconds):
            with self.lock:
                try:
                    self.exchange({"op": "heartbeat"})
                except OSError, NotificationError:
                    if not self.stopped.is_set():
                        try:
                            self.reconnect()
                        except OSError, NotificationError:
                            if self.channel is not None:
                                self.channel.close()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Release only after commit/rollback; never repeat a committed database write."""
        self.stopped.set()
        if self.lease is not None:
            self.lease.close()
        try:
            with self.lock:
                try:
                    if self.lease is not None:
                        self.exchange(
                            {
                                "op": "end",
                                "id": self.lease.identifier,
                                "committed": exc_type is None,
                            }
                        )
                except OSError, NotificationError:
                    self.reconnect()
        except (OSError, NotificationError) as exc:
            if exc_type is None:
                raise NotificationError(
                    "Database write committed, but event notification recovery failed"
                ) from exc
        finally:
            if self.channel is not None:
                self.channel.close()
            if self.worker is not None:
                self.worker.join(
                    timeout=self.client.settings.recovery_seconds
                    + self.client.settings.acknowledgment_seconds
                )


class EventNotifications:
    """Keep a service alive while a database publisher is in use, without eager startup."""

    def __init__(
        self, database: DatabaseSessions, settings: TransportSettings | None = None
    ) -> None:
        self.client: NotificationClient = NotificationClient(
            NotificationEndpoint.for_database(database), settings
        )
        self.control: NotificationChannel | None = None
        self.control_lock: Lock = Lock()

    def keep_alive(self) -> None:
        """Lazily establish a control connection without starting a transaction."""
        with self.control_lock:
            if self.control is not None:
                try:
                    self.control.request({"op": "heartbeat"})
                    return
                except OSError, NotificationError:
                    self.control.close()
            self.control, _ = self.client.connect("publisher")

    def transaction(self) -> PublisherTransaction:
        """Return the registration context installed around database writes."""
        return PublisherTransaction(self)

    def close(self) -> None:
        """Allow idle service shutdown after the database publisher closes."""
        with self.control_lock:
            if self.control is not None:
                self.control.close()
                self.control = None
