"""Report bounded foreground maintenance progress without writing to the managed database."""

from __future__ import annotations

import logging
from collections.abc import Callable
from time import monotonic


class OperationProgress:
    """Flush phase changes and periodic counts through a caller-owned display or logger."""

    INTERVAL_SECONDS: int = 5

    def __init__(self, operation: str, notify: Callable[[str], None] | None = None) -> None:
        self.operation: str = operation
        self.notify: Callable[[str], None] | None = notify
        self.started: float = monotonic()
        self.last_report: float = self.started
        self.phase: str = ""

    def report(self, phase: str, detail: str = "") -> None:
        """Emit immediately for a new phase, otherwise at most once every five seconds."""
        now = monotonic()
        if phase == self.phase and now - self.last_report < self.INTERVAL_SECONDS:
            return
        self.phase = phase
        self.last_report = now
        message = f"{self.operation}: {phase} | {now - self.started:.1f}s elapsed"
        if detail:
            message += f" | {detail}"
        if self.notify is None:
            logging.getLogger(__name__).info(message)
        else:
            try:
                self.notify(message)
            except OSError, ValueError:
                pass
