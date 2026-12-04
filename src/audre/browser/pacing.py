"""Centralize interruptible human pacing without removing correctness waits."""

from __future__ import annotations

from datetime import UTC, datetime
from collections.abc import Callable
from random import Random
from threading import Event
from typing import Literal

from audre.domain.errors import AudreError, ErrorCategory
from audre.domain.contracts import Event as DiagnosticEvent
from audre.diagnostics.logging import EventLogging


class PacingPolicy:
    """Pace work units; Camoufox owns cursor trajectories rather than duplicate interpolation."""

    def __init__(
        self,
        mode: Literal["human", "fast"] = "human",
        *,
        cancellation: Event | None = None,
        random_source: Random | None = None,
        waiter: Callable[[float], bool] | None = None,
    ) -> None:
        self.mode: Literal["human", "fast"] = mode
        self.cancellation: Event = cancellation or Event()
        self.random: Random = random_source or Random()
        self.waiter: Callable[[float], bool] = waiter or self.cancellation.wait
        self.actions: int = 0
        EventLogging.event(
            DiagnosticEvent(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="browser.pacing",
                message="Browser pacing configured",
                details={"mode": mode},
            )
        )

    def check(self) -> None:
        """Interrupt work before touching the browser after cancellation."""
        if self.cancellation.is_set():
            raise AudreError("Browser work cancelled", ErrorCategory.CANCELLATION)

    def wait(self, reason: str, lower: float, upper: float, *, required: bool = False) -> None:
        """Apply bounded variation; fast mode retains explicitly required recovery waits."""
        self.check()
        if self.mode == "fast" and not required:
            return
        duration = self.random.uniform(lower, upper)
        EventLogging.event(
            DiagnosticEvent(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="browser.wait",
                message="Browser pacing wait",
                details={"reason": reason, "delay_seconds": duration},
            )
        )
        if self.waiter(duration):
            raise AudreError("Browser wait cancelled", ErrorCategory.CANCELLATION)
        self.check()

    def action(self, kind: str) -> None:
        """Pace one meaningful action and occasional sustained-work breaks."""
        self.wait(f"action:{kind}", 0.6, 1.8)
        self.actions += 1
        if self.actions % 50 == 0:
            self.wait("sustained-work break", 10, 30)

    def review(self) -> None:
        """Allow a bounded reading pause after retrieving a meaningful page."""
        self.wait("page review", 2, 5)
