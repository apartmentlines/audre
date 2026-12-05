"""Exercise real local sockets, independent subscribers and restart-safe write registration."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
import os
import select
import selectors
import socket
import subprocess
import sys
import time
from threading import Event as Signal

import pytest
from sqlalchemy import URL

from audre.diagnostics.events import EventWriter
from audre.diagnostics.broker import NotificationBroker, Peer, Registration
from audre.diagnostics.notifications import (
    EventNotifications,
    EventSubscription,
    NotificationClient,
)
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.stream import EventStream
from audre.diagnostics.transport import (
    NotificationChannel,
    NotificationEndpoint,
    NotificationError,
    PendingWrite,
    TransportSettings,
)
from audre.domain.contracts import Event, JsonObject
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database


class NotificationFixture:
    """Publish deterministic metadata through real serialized transactions."""

    @staticmethod
    def event() -> Event:
        """Return a synthetic event without external dependencies."""
        return Event(
            occurred_at=datetime.now(UTC), severity="info", operation="test", message="Test"
        )

    @staticmethod
    def position(database: Database) -> int:
        """Inspect committed state independently of socket counters."""
        with database.read() as session:
            return EventStream.state(session).high_water

    @staticmethod
    def line(worker: subprocess.Popen[str]) -> str:
        """Bound readiness waits so failed child startup cannot hang a test."""
        assert worker.stdout is not None
        assert select.select([worker.stdout], [], [], 10)[0], "Worker did not reach its boundary"
        return worker.stdout.readline().strip()


def test_multiple_subscribers_receive_change_without_competing(database: Database) -> None:
    """Each viewer sees a wakeup; neither consumes the other's notification."""
    notifications = EventNotifications(database)
    first = notifications.client.subscriber()
    second = notifications.client.subscriber()
    database.observe_transaction = notifications.transaction
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            one = workers.submit(first.wait)
            two = workers.submit(second.wait)
            EventWriter(database, SecretRedactor()).append(NotificationFixture.event())
            assert one.result(timeout=5) in {"commit", "transaction_closed"}
            assert two.result(timeout=5) in {"commit", "transaction_closed"}
        assert NotificationFixture.position(database) == 1
    finally:
        first.close()
        second.close()
        notifications.close()
        database.observe_transaction = None


def test_closed_pending_leases_are_cleaned_after_generation_rotation(database: Database) -> None:
    """Restore maintenance must not leave an obsolete lease file keeping the broker alive."""
    endpoint = NotificationEndpoint.for_database(database)
    pending = PendingWrite(endpoint)
    pending.close()
    path = endpoint.directory / "pending" / pending.identifier
    assert path.exists()
    EventStream.rotate(database)
    current = NotificationEndpoint.for_database(database)
    broker = NotificationBroker(current)
    try:
        broker.wait_lease(pending.identifier)
        assert not path.exists()
        broker.finish_leases()
    finally:
        broker.close()


def test_socket_is_published_only_after_private_permissions(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connecting reader never observes the bind-to-chmod startup window."""
    endpoint = NotificationEndpoint.for_database(database)
    broker = NotificationBroker(
        endpoint, TransportSettings(heartbeat_seconds=0.01, idle_seconds=0.05)
    )
    chmod = os.chmod
    private = Signal()

    def check(path: str | Path, mode: int) -> None:
        if Path(path).name == ".binding.sock":
            assert not endpoint.socket_path.exists()
            private.set()
        chmod(path, mode)

    monkeypatch.setattr("audre.diagnostics.broker.os.chmod", check)
    broker.serve()
    assert private.is_set()


def test_notification_during_replay_is_retained_until_wait(database: Database) -> None:
    """Subscribing before history prevents the read-to-wait missed-notification race."""
    notifications = EventNotifications(database)
    subscriber = notifications.client.subscriber()
    database.observe_transaction = notifications.transaction
    try:
        for _ in range(3):
            EventWriter(database, SecretRedactor()).append(NotificationFixture.event())
        with ThreadPoolExecutor(max_workers=1) as worker:
            assert worker.submit(subscriber.wait).result(timeout=5) in {
                "commit",
                "transaction_closed",
            }
        assert NotificationFixture.position(database) == 3
    finally:
        subscriber.close()
        notifications.close()
        database.observe_transaction = None


def test_broker_restart_recovers_lease_before_publisher_reconnects(database: Database) -> None:
    """A restarted service tracks an outstanding write even without its publisher socket."""
    notifications = EventNotifications(database, TransportSettings(heartbeat_seconds=30))
    writer = EventWriter(database, SecretRedactor())
    database.observe_transaction = None
    subscriber = notifications.client.subscriber()
    registration = notifications.transaction()
    registration.__enter__()
    try:
        broker = notifications.client.children[0]
        broker.kill()
        broker.wait(timeout=5)
        assert subscriber.wait() == "reconnected"
        assert NotificationFixture.position(database) == 0
        writer.append(NotificationFixture.event())
        registration.stopped.set()
        assert registration.lease is not None and registration.channel is not None
        registration.channel.close()
        registration.lease.close()
        with ThreadPoolExecutor(max_workers=1) as worker:
            assert worker.submit(subscriber.wait).result(timeout=5) == "transaction_closed"
        assert NotificationFixture.position(database) == 1
    finally:
        registration.__exit__(None, None, None)
        subscriber.close()
        notifications.close()


def test_rendezvous_converges_across_symlink_and_hardlink_aliases(
    database: Database,
    database_path: Path,
    tmp_path: Path,
) -> None:
    """Sequential alias opens discover the same per-user SQLite service."""
    canonical = NotificationEndpoint.for_database(database)
    database.close()
    symlink = tmp_path / "linked.sqlite"
    symlink.symlink_to(database_path)
    hardlink = tmp_path / "hardlinked.sqlite"
    hardlink.hardlink_to(database_path)
    for path in (symlink, hardlink):
        alias = Database(URL.create("sqlite", database=str(path)))
        try:
            assert NotificationEndpoint.for_database(alias) == canonical
        finally:
            alias.close()


def test_unsafe_endpoint_and_unsupported_database_are_rejected(tmp_path: Path) -> None:
    """Never silently replace unsupported transports with polling or unsafe sockets."""
    path = tmp_path / "public"
    path.mkdir(mode=0o755)
    with pytest.raises(ConfigurationError, match="private"):
        NotificationEndpoint.private_directory(path)
    memory = Database("sqlite:///:memory:")
    try:
        with pytest.raises(ConfigurationError, match="SQLite database file"):
            NotificationEndpoint.for_database(memory)
    finally:
        memory.close()


def test_malformed_peer_does_not_break_other_subscriptions(database: Database) -> None:
    """Bounded framing isolates a malformed client from healthy viewers."""
    client = NotificationClient(NotificationEndpoint.for_database(database))
    subscriber = client.subscriber()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5)
            connection.connect(str(client.endpoint.socket_path))
            connection.sendall(b"not-json\n")
            assert connection.recv(1) == b""
        publisher, _ = client.connect("publisher")
        try:
            publisher.request({"op": "invalidate"})
            with ThreadPoolExecutor(max_workers=1) as worker:
                assert worker.submit(subscriber.wait).result(timeout=5) == "reconnected"
        finally:
            publisher.close()
    finally:
        subscriber.close()


@pytest.mark.parametrize("action", ["crash-before", "crash-after"])
def test_publisher_process_death_wakes_subscribers_at_commit_boundary(
    database: Database,
    database_path: Path,
    action: str,
) -> None:
    """Real process death rolls back or exposes committed data without an explicit end frame."""
    client = NotificationClient(NotificationEndpoint.for_database(database))
    subscriber = client.subscriber()
    command = [
        sys.executable,
        str(Path(__file__).parent / "workers" / "event_worker.py"),
        "--database",
        str(database_path),
        "--action",
        action,
    ]
    worker = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        assert NotificationFixture.line(worker) == "written"
        assert worker.stdin is not None
        worker.stdin.write("continue\n")
        worker.stdin.flush()
        if action == "crash-after":
            assert NotificationFixture.line(worker) == "committed"
            worker.stdin.write("exit\n")
            worker.stdin.flush()
        worker.wait(timeout=10)
        assert worker.returncode == 23
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(subscriber.wait).result(timeout=5) in {
                "publisher_lost",
                "transaction_closed",
            }
        assert NotificationFixture.position(database) == int(action == "crash-after")
    finally:
        if worker.poll() is None:
            worker.kill()
        worker.communicate(timeout=5)
        subscriber.close()


def test_lost_commit_acknowledgment_does_not_repeat_the_write(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Notification recovery invalidates readers without repeating an already committed event."""
    client = NotificationClient(NotificationEndpoint.for_database(database))
    subscriber = client.subscriber()
    request = NotificationChannel.request
    dropped = False

    def lose_ack(channel: NotificationChannel, message: JsonObject) -> JsonObject:
        nonlocal dropped
        if message["op"] == "end" and not dropped:
            dropped = True
            channel.send(message)
            channel.close()
            raise NotificationError("simulated acknowledgment loss")
        return request(channel, message)

    monkeypatch.setattr(NotificationChannel, "request", lose_ack)
    try:
        EventWriter(database, SecretRedactor()).append(NotificationFixture.event())
        assert dropped and NotificationFixture.position(database) == 1
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(subscriber.wait).result(timeout=5) in {
                "commit",
                "transaction_closed",
                "reconnected",
            }
    finally:
        subscriber.close()


def test_idle_subscriber_and_slow_output_remain_bounded(database: Database) -> None:
    """Long idle waits survive; repeated broadcasts coalesce into a single queued wakeup."""
    broker = NotificationBroker(NotificationEndpoint.for_database(database))
    server, client = socket.socketpair()
    peer = Peer(server, role="subscriber", waiting=True, last_seen=time.monotonic() - 60)
    broker.peers.add(peer)
    broker.selector.register(server, selectors.EVENT_READ, peer)
    try:
        for _ in range(10000):
            broker.broadcast("commit")
        broker.supervise()
        assert peer in broker.peers
        assert len(peer.outgoing) < 200
        for _ in range(10000):
            broker.reply(peer, {"op": "changed", "counter": broker.counter})
        assert peer not in broker.peers
        assert len(peer.outgoing) < broker.settings.maximum_frame + 200
    finally:
        client.close()
        broker.close()


def test_heartbeat_expiry_invalidates_once_without_database_polling(database: Database) -> None:
    """A missing publisher heartbeat wakes waiters and does not become a recurring scan."""
    broker = NotificationBroker(NotificationEndpoint.for_database(database))
    broker.pending["pending"] = Registration(last_seen=time.monotonic() - 60)
    try:
        broker.supervise()
        assert broker.counter == 1 and broker.reason == "publisher_unresponsive"
        broker.supervise()
        assert broker.counter == 1
    finally:
        broker.close()


def test_concurrent_startup_and_stale_socket_recovery(database: Database) -> None:
    """A stale endpoint and racing clients still converge on one healthy lifetime lease."""
    endpoint = NotificationEndpoint.for_database(database)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
        stale.bind(str(endpoint.socket_path))
        endpoint.socket_path.chmod(0o600)
    clients = [NotificationClient(endpoint) for _ in range(3)]
    with ThreadPoolExecutor(max_workers=3) as workers:
        subscribers = list(workers.map(NotificationClient.subscriber, clients))
    try:
        publisher, _ = clients[0].connect("publisher")
        try:
            publisher.request({"op": "invalidate"})
            with ThreadPoolExecutor(max_workers=3) as workers:
                responses = list(workers.map(EventSubscription.wait, subscribers))
            assert responses == ["reconnected"] * 3
        finally:
            publisher.close()
    finally:
        for subscriber in subscribers:
            subscriber.close()
