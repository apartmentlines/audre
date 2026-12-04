"""Serve private blocking event-change subscriptions without reading the database."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import queue
import selectors
import socket
import stat
from threading import Thread
import time
from uuid import UUID

import portalocker

from audre.diagnostics.transport import (
    NotificationEndpoint,
    NotificationError,
    NotificationFrame,
    PendingWrite,
    TransportSettings,
)
from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, ConfigurationError


@dataclass(eq=False)
class Peer:
    """Keep bounded connection state in the single broker event loop."""

    connection: socket.socket
    incoming: bytearray = field(default_factory=bytearray)
    outgoing: bytearray = field(default_factory=bytearray)
    role: str | None = None
    waiting: bool = False
    pending: str | None = None
    last_seen: float = field(default_factory=time.monotonic)


@dataclass
class Registration:
    """Supervise one recoverable pending lease until completion or process death."""

    last_seen: float = field(default_factory=time.monotonic)
    expired: bool = False


class NotificationBroker:
    """Multiplex independent subscribers and coalesce wakeups with a change counter."""

    wake_read: socket.socket
    wake_write: socket.socket

    def __init__(
        self, endpoint: NotificationEndpoint, settings: TransportSettings | None = None
    ) -> None:
        self.endpoint: NotificationEndpoint = endpoint
        self.settings: TransportSettings = settings or TransportSettings()
        self.selector: selectors.BaseSelector = selectors.DefaultSelector()
        self.peers: set[Peer] = set()
        self.pending: dict[str, Registration] = {}
        self.counter: int = 0
        self.reason: str = "started"
        self.completed: queue.Queue[str] = queue.Queue(maxsize=self.settings.maximum_pending)
        self.wake_read, self.wake_write = socket.socketpair()
        self.wake_read.setblocking(False)
        self.wake_write.setblocking(False)
        self.idle_since: float = time.monotonic()

    def serve(self) -> None:
        """Hold a lifetime lease and accept clients until the service is truly idle."""
        NotificationEndpoint.private_directory(self.endpoint.directory)
        NotificationEndpoint.private_directory(self.endpoint.directory / "pending")
        descriptor = os.open(
            self.endpoint.directory / "broker.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "a+b") as lease:
            info = os.fstat(lease.fileno())
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise ConfigurationError("Event service lease has unsafe permissions")
            try:
                portalocker.lock(lease, portalocker.LOCK_EX | portalocker.LOCK_NB)
            except portalocker.exceptions.LockException:
                self.close()
                return
            try:
                self.listen()
            finally:
                self.close()
                self.endpoint.socket_path.unlink(missing_ok=True)
                portalocker.unlock(lease)

    def listen(self) -> None:
        """Drive socket readiness and liveness timers; never query event storage."""
        if self.endpoint.socket_path.exists():
            self.endpoint.validate_socket()
            self.endpoint.socket_path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            binding = self.endpoint.directory / ".binding.sock"
            if binding.exists():
                info = binding.lstat()
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                    raise ConfigurationError("Event service binding path is not an owned socket")
                binding.unlink()
            listener.bind(str(binding))
            os.chmod(binding, 0o600)
            listener.listen()
            os.replace(binding, self.endpoint.socket_path)
            listener.setblocking(False)
            self.selector.register(listener, selectors.EVENT_READ, "listener")
            self.selector.register(self.wake_read, selectors.EVENT_READ, "completed")
            for path in (self.endpoint.directory / "pending").iterdir():
                self.watch(PendingWrite.validate_id(path.name))
            while True:
                for key, mask in self.selector.select(timeout=self.settings.heartbeat_seconds):
                    if key.data == "listener":
                        self.accept(listener)
                    elif key.data == "completed":
                        self.finish_leases()
                    else:
                        self.process_peer(key.data, mask)
                self.supervise()
                if self.peers or self.pending:
                    self.idle_since = time.monotonic()
                elif time.monotonic() - self.idle_since >= self.settings.idle_seconds:
                    return

    def accept(self, listener: socket.socket) -> None:
        """Bound the number of connections before allocating per-peer buffers."""
        connection, _ = listener.accept()
        if len(self.peers) >= self.settings.maximum_clients:
            connection.close()
            return
        connection.setblocking(False)
        peer = Peer(connection)
        self.peers.add(peer)
        self.selector.register(connection, selectors.EVENT_READ, peer)

    def process_peer(self, peer: Peer, mask: int) -> None:
        """Consume bounded protocol messages without blocking on a slow consumer."""
        try:
            if mask & selectors.EVENT_READ:
                chunk = peer.connection.recv(4096)
                if not chunk:
                    self.disconnect(peer)
                    return
                peer.incoming.extend(chunk)
                if len(peer.incoming) > self.settings.maximum_frame:
                    raise NotificationError("Notification frame exceeds its size limit")
                while b"\n" in peer.incoming:
                    line, _, rest = peer.incoming.partition(b"\n")
                    peer.incoming = bytearray(rest)
                    self.message(peer, NotificationFrame.decode(line))
                    if peer not in self.peers:
                        return
            if mask & selectors.EVENT_WRITE and peer.outgoing:
                sent = peer.connection.send(peer.outgoing)
                del peer.outgoing[:sent]
                self.interests(peer)
        except OSError, NotificationError, ValueError, KeyError, TypeError:
            self.disconnect(peer)

    def message(self, peer: Peer, message: JsonObject) -> None:
        """Validate role-specific requests and preserve atomic counter-based waiting."""
        peer.last_seen = time.monotonic()
        operation = message["op"]
        if peer.role is None:
            if (
                operation != "hello"
                or message.get("protocol") != 1
                or message.get("generation") != self.endpoint.generation
            ):
                raise NotificationError("Notification handshake does not match this installation")
            role = message.get("role")
            if role not in {"publisher", "subscriber"}:
                raise NotificationError("Invalid notification role")
            peer.role = str(role)
            self.reply(
                peer,
                {"op": "ready", "counter": self.counter, "generation": self.endpoint.generation},
            )
        elif peer.role == "subscriber":
            counter = message.get("counter")
            if (
                operation != "wait"
                or type(counter) is not int
                or counter < 0
                or counter > self.counter
                or peer.waiting
            ):
                raise NotificationError("Invalid subscription wait")
            if counter != self.counter:
                self.reply(peer, self.change())
            else:
                peer.waiting = True
        else:
            self.publisher_message(peer, message)

    def publisher_message(self, peer: Peer, message: JsonObject) -> None:
        """Acknowledge registration before writes and broadcast only completed changes."""
        operation = message["op"]
        if operation == "begin":
            identifier = PendingWrite.validate_id(message.get("id"))
            if peer.pending is not None:
                raise NotificationError("Publisher already has pending work")
            self.watch(identifier)
            peer.pending = identifier
            self.pending[identifier] = Registration()
        elif operation == "heartbeat":
            if peer.pending is not None and peer.pending in self.pending:
                self.pending[peer.pending].last_seen = time.monotonic()
        elif operation == "end":
            identifier = PendingWrite.validate_id(message.get("id"))
            if identifier != peer.pending:
                raise NotificationError("Unknown pending transaction")
            peer.pending = None
            self.broadcast("commit")
        elif operation == "invalidate":
            self.broadcast("reconnected")
        else:
            raise NotificationError("Invalid publisher operation")
        self.reply(peer, {"op": "ack", "counter": self.counter})

    def reply(self, peer: Peer, message: JsonObject) -> None:
        """Keep outbound memory bounded even when a client stops reading."""
        if peer not in self.peers:
            return
        if not peer.outgoing:
            peer.last_seen = time.monotonic()
        peer.outgoing.extend(NotificationFrame.encode(message, self.settings.maximum_frame))
        if len(peer.outgoing) > self.settings.maximum_frame:
            self.disconnect(peer)
            return
        self.interests(peer)

    def interests(self, peer: Peer) -> None:
        """Request write readiness only while a bounded response is pending."""
        if peer in self.peers:
            mask = selectors.EVENT_READ | (selectors.EVENT_WRITE if peer.outgoing else 0)
            self.selector.modify(peer.connection, mask, peer)

    def change(self) -> JsonObject:
        """Describe availability without event IDs, payloads or database URLs."""
        return {"op": "changed", "counter": self.counter, "reason": self.reason}

    def broadcast(self, reason: str) -> None:
        """Coalesce notifications until each subscriber next waits on its own counter."""
        self.counter += 1
        self.reason = reason
        for peer in tuple(self.peers):
            if peer.waiting:
                peer.waiting = False
                self.reply(peer, self.change())

    def disconnect(self, peer: Peer) -> None:
        """Wake readers when a pending publisher disappears, regardless of commit outcome."""
        if peer not in self.peers:
            return
        self.peers.remove(peer)
        self.selector.unregister(peer.connection)
        peer.connection.close()
        if peer.pending is not None:
            self.broadcast("publisher_lost")

    def watch(self, identifier: str) -> None:
        """Register a lease watcher recoverable after broker restart."""
        if identifier in self.pending:
            return
        if len(self.pending) >= self.settings.maximum_pending:
            raise NotificationError("Too many pending event transactions")
        path = self.endpoint.directory / "pending" / identifier
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise NotificationError("Pending transaction has unsafe permissions")
        self.pending[identifier] = Registration()
        Thread(target=self.wait_lease, args=(identifier,), daemon=True).start()

    def wait_lease(self, identifier: str) -> None:
        """Block on the OS lease; process death releases it without polling."""
        path = self.endpoint.directory / "pending" / identifier
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "rb") as stream:
                portalocker.lock(stream, portalocker.LOCK_EX)
                try:
                    path.unlink(missing_ok=True)
                finally:
                    portalocker.unlock(stream)
        except OSError, NotificationError, UnicodeError:
            pass
        self.completed.put(identifier)
        try:
            self.wake_write.send(b"x")
        except OSError:
            pass

    def finish_leases(self) -> None:
        """Drain bounded completed leases and invalidate even after missed acknowledgments."""
        try:
            self.wake_read.recv(4096)
        except BlockingIOError:
            pass
        while True:
            try:
                identifier = self.completed.get_nowait()
            except queue.Empty:
                return
            self.pending.pop(identifier, None)
            self.broadcast("transaction_closed")

    def supervise(self) -> None:
        """Time out unhealthy connections without periodic event discovery reads."""
        now = time.monotonic()
        for peer in tuple(self.peers):
            if (
                peer.role is None or peer.pending is not None or peer.outgoing
            ) and now - peer.last_seen > self.settings.liveness_seconds:
                self.disconnect(peer)
        for registration in self.pending.values():
            if (
                not registration.expired
                and now - registration.last_seen > self.settings.liveness_seconds
            ):
                registration.expired = True
                self.broadcast("publisher_unresponsive")

    def close(self) -> None:
        """Close sockets so consumers reconnect and re-read committed state."""
        for peer in tuple(self.peers):
            self.disconnect(peer)
        self.selector.close()
        self.wake_read.close()
        self.wake_write.close()


class BrokerApplication:
    """Run the automatically managed local service with no application credentials."""

    def run(self) -> int:
        """Parse private service arguments and own its lifetime lease."""
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--directory", type=Path, required=True)
        parser.add_argument("--generation", type=UUID, required=True)
        parser.add_argument("--debug", action="store_true")
        args = parser.parse_args()
        logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO)
        try:
            NotificationBroker(NotificationEndpoint(args.directory, str(args.generation))).serve()
        except (OSError, AudreError) as exc:
            logging.getLogger(__name__).error(
                f"Event notification service stopped: {type(exc).__name__}"
            )
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(BrokerApplication().run())
