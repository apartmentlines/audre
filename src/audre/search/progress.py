"""Report bounded sync activity with confirmed counts and asynchronous task status."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic

from audre.diagnostics.logging import EventLogging
from audre.domain.contracts import Event


class SearchProgress:
    """Record phase changes and five-second heartbeats without estimating indexing speed."""

    INTERVAL_SECONDS: int = 5

    def __init__(
        self,
        notify: Callable[[Event], None] | None = None,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.notify: Callable[[Event], None] | None = notify
        self.clock: Callable[[], float] = clock
        self.started: float = clock()
        self.last_report: float = self.started
        self.phase: str = ""
        self.remote_scanned: int = 0
        self.checked: int = 0
        self.indexed: int = 0
        self.deleted: int = 0
        self.failed: int = 0
        self.task_id: int | None = None
        self.task_status: str | None = None

    def report(self, phase: str | None = None) -> None:
        """Emit safe metadata immediately on phase changes, otherwise at a bounded cadence."""
        now = self.clock()
        changed = phase is not None and phase != self.phase
        if phase is not None:
            self.phase = phase
        if not changed and now - self.last_report < self.INTERVAL_SECONDS:
            return
        elapsed = round(now - self.started, 1)
        waiting = f"; task {self.task_id} {self.task_status}" if self.task_id is not None else ""
        event = Event(
            occurred_at=datetime.now(UTC),
            severity="warning" if self.phase in {"stopped", "incomplete"} else "info",
            operation="search.sync.progress",
            message=(
                f"Search sync: {self.phase} | {elapsed:.1f}s elapsed | "
                + f"{self.remote_scanned} remote scanned, {self.checked} records checked, "
                + f"{self.indexed} indexed, {self.deleted} deleted, {self.failed} failed{waiting}"
            ),
            details={
                "phase": self.phase,
                "elapsed_seconds": elapsed,
                "remote_scanned": self.remote_scanned,
                "checked": self.checked,
                "indexed": self.indexed,
                "deleted": self.deleted,
                "failed": self.failed,
                "task_id": self.task_id,
                "task_status": self.task_status,
            },
        )
        EventLogging.event(event)
        if self.notify is not None:
            try:
                self.notify(event)
            except OSError, ValueError:
                self.notify = None
        self.last_report = now
