"""Aggregate real collection observations without periodic fake progress or payload logging."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic

from audre.domain.contracts import Event, JsonObject
from audre.domain.retrieval import CollectionScope


class CollectionProgress:
    """Throttle INFO counts per target/pass while retaining meaningful DEBUG changes."""

    def __init__(
        self,
        emit: Callable[[Event], None],
        scope: CollectionScope,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.emit: Callable[[Event], None] = emit
        self.scope: CollectionScope = scope
        self.clock: Callable[[], float] = clock
        self.pass_name: str | None = None
        self.last_time: float = clock()
        self.last_counts: JsonObject = {}
        self.reported_counts: JsonObject = {}

    def start(self, pass_name: str) -> None:
        """Begin a new pass without emitting a fabricated count or resetting target totals."""
        self.pass_name = pass_name
        self.last_time = self.clock()
        self.last_counts = {}
        self.reported_counts = {}

    def traversal(self, action: str, details: JsonObject | None = None) -> None:
        """Describe pagination/expansion decisions without retaining source cursors or bodies."""
        self.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="collection.traversal",
                message="Collection traversal decision",
                site=self.scope.site,
                entities=[self.scope.entity],
                details={
                    "target": self.scope.target,
                    "pass": self.pass_name,
                    "action": action,
                    **(details or {}),
                },
            )
        )

    def observe(self, counts: JsonObject, *, final: bool = False) -> None:
        """Emit only on work calls, at most every five seconds, plus unconditional completion."""
        if self.pass_name is None:
            return
        now = self.clock()
        details = {
            "target": self.scope.target,
            "pass": self.pass_name,
            "count_scope": "target_observed",
            **counts,
        }
        if counts != self.last_counts:
            self.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="debug",
                    operation="collection.traversal",
                    message="Observed collection counts changed",
                    site=self.scope.site,
                    entities=[self.scope.entity],
                    details=details,
                )
            )
            self.last_counts = dict(counts)
        if final or counts != self.reported_counts and now - self.last_time >= 5:
            self.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="info",
                    operation="collection.progress",
                    message=(
                        "Collection pass observations complete" if final else "Collection progress"
                    ),
                    site=self.scope.site,
                    entities=[self.scope.entity],
                    details=details | {"final": final},
                )
            )
            self.last_time = now
            self.reported_counts = dict(counts)
        if final:
            self.pass_name = None
