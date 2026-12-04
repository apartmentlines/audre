"""Drain durable history and then block on notifications with no discovery polling."""

from __future__ import annotations

from collections.abc import Callable, Generator
from threading import Event as Signal

from audre.diagnostics.notifications import EventSubscription, NotificationClient
from audre.diagnostics.reader import EventReader, EventScan
from audre.diagnostics.transport import NotificationEndpoint, NotificationError
from audre.domain.event_queries import LocalEventQuery
from audre.domain.errors import AudreError


class EventFollower:
    """Own one cancellable viewing session and its last acknowledged scan boundary."""

    def __init__(
        self,
        reader: EventReader,
        request: LocalEventQuery,
        *,
        client: NotificationClient | None = None,
        reconcile: Callable[[], None] | None = None,
    ) -> None:
        self.reader: EventReader = reader
        self.request: LocalEventQuery = LocalEventQuery.model_validate(request.model_dump())
        self.client: NotificationClient | None = client
        self.reconcile: Callable[[], None] | None = reconcile
        self.subscription: EventSubscription | None = None
        self.cancelled: Signal = Signal()
        self.position: int = request.after_event_id or 0
        self.resume_cursor: str | None = None
        self.reason: str = "snapshot_complete"
        self.initial_scan: EventScan | None = None
        self.prepared: bool = False

    def prepare(self) -> None:
        """Validate and subscribe before replacing a working viewer or starting a worker."""
        if self.prepared:
            return
        try:
            if self.request.follow:
                if self.subscription is None:
                    client = self.client or NotificationClient(
                        NotificationEndpoint.for_database(self.reader.database)
                    )
                    self.subscription = client.subscriber()
                if self.reconcile is not None:
                    self.reconcile()
            self.initial_scan = self.reader.scan(self.request)
            self.position = self.initial_scan.start_position
            self.resume_cursor = self.initial_scan.start_checkpoint
            self.prepared = True
        except BaseException:
            if self.subscription is not None:
                self.subscription.close()
            raise

    def pages(self) -> Generator[EventScan, None, None]:
        """Subscribe before taking history snapshots, drain immediately, and wait atomically."""
        current = self.request
        try:
            if self.cancelled.is_set():
                self.reason = "detached"
                return
            self.prepare()
            while not self.cancelled.is_set():
                scan = self.initial_scan or self.reader.scan(current)
                self.initial_scan = None
                if self.request.run_id is not None and scan.run_outcome is None:
                    raise AudreError(
                        "Selected run state is no longer available; resume from the last checkpoint"
                    )
                yield scan
                if self.cancelled.is_set():
                    self.reason = "detached"
                    return
                self.acknowledge(scan)
                if scan.batch.next_cursor is not None:
                    current = self.continuation(cursor=scan.batch.next_cursor)
                    continue
                if not self.request.follow:
                    return
                if scan.run_outcome is not None and scan.run_outcome.terminal:
                    if scan.position >= scan.high_water:
                        self.reason = "run_completed"
                        return
                    current = self.continuation(resume=scan.checkpoint)
                    continue
                if self.subscription is None:
                    raise NotificationError("Event follower has no subscription")
                reason = self.subscription.wait()
                if self.reconcile is not None and reason in {
                    "publisher_lost",
                    "publisher_unresponsive",
                    "transaction_closed",
                    "reconnected",
                }:
                    self.reconcile()
                current = self.continuation(resume=scan.checkpoint)
            self.reason = "detached"
        except NotificationError:
            if not self.cancelled.is_set():
                self.reason = "transport_error"
                raise
            self.reason = "detached"
        finally:
            if self.subscription is not None:
                self.subscription.close()

    def continuation(
        self, *, cursor: str | None = None, resume: str | None = None
    ) -> LocalEventQuery:
        """Reuse semantic filters while replacing mutually exclusive selection controls."""
        return LocalEventQuery.model_validate(
            self.request.filters()
            | {
                "page_size": self.request.page_size,
                "cursor": cursor,
                "resume": resume,
            }
        )

    def acknowledge(self, scan: EventScan) -> None:
        """Advance only after the consumer has rendered or intentionally discarded a batch."""
        self.position = scan.position
        self.resume_cursor = scan.checkpoint

    def stop(self) -> None:
        """Detach just this reader and interrupt its blocking socket wait."""
        self.cancelled.set()
        if self.subscription is not None:
            self.subscription.close()
