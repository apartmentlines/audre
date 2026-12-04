"""Observe foreground executions independently of their collection lifecycle."""

from __future__ import annotations

from threading import Thread
from types import TracebackType
from typing import Self, TextIO

from audre.cli.event_output import EventOutput
from audre.diagnostics.follow import EventFollower
from audre.diagnostics.notifications import EventSubscription, NotificationClient
from audre.diagnostics.reader import EventReader
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.transport import NotificationEndpoint
from audre.domain.contracts import ProfileRun
from audre.domain.event_queries import LocalEventQuery
from audre.domain.errors import ConfigurationError


class RunEventView:
    """Register before execution and drain the run before its final result envelope."""

    def __init__(
        self, reader: EventReader, output: TextIO, redactor: SecretRedactor, *, debug: bool = False
    ) -> None:
        self.reader: EventReader = reader
        self.output: EventOutput = EventOutput(output, output, debug=debug, redactor=redactor)
        self.subscription: EventSubscription | None = None
        self.follower: EventFollower | None = None
        self.worker: Thread | None = None
        self.debug: bool = debug

    def report(self, message: str) -> None:
        """Best-effort viewer diagnostics must never change the execution's outcome."""
        try:
            with self.output.lock:
                self.output.notices.write(
                    self.output.renderer.clean(self.output.redactor.text(message)) + "\n"
                )
                self.output.notices.flush()
        except Exception:
            pass

    def __enter__(self) -> Self:
        """Subscribe before the first execution transaction to close the attachment race."""
        try:
            self.subscription = NotificationClient(
                NotificationEndpoint.for_database(self.reader.database)
            ).subscriber()
        except ConfigurationError:
            raise
        except Exception as exc:
            self.report(f"Progress display unavailable: {exc}; recorded events remain available.")
        return self

    def started(self, run: ProfileRun) -> None:
        """Publish the run identity promptly, then observe it on a separate worker."""
        self.report(f"Run {run.id.value}")
        if self.subscription is None:
            return
        try:
            self.follower = EventFollower(
                self.reader,
                LocalEventQuery(
                    run_id=run.id.value,
                    tail="all",
                    follow=True,
                    severity="debug" if self.debug else "info",
                ),
            )
            self.follower.subscription = self.subscription
            self.follower.prepare()
            self.worker = Thread(target=self.consume, daemon=True, name="audre-run-view")
            self.worker.start()
        except Exception as exc:
            self.report(f"Progress display failed: {exc}; execution continues.")
            self.subscription.close()

    def consume(self) -> None:
        """Contain output failures inside the observer, preserving durable collection."""
        if self.follower is not None:
            try:
                self.output.run(self.follower)
            except Exception as exc:
                self.follower.stop()
                self.report(f"Progress display failed: {exc}; execution continues.")

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Drain terminal state after success; detach promptly when execution unwinds."""
        try:
            if exc_type is not None and self.follower is not None:
                self.follower.stop()
            if self.worker is not None:
                self.worker.join()
        finally:
            if self.subscription is not None:
                self.subscription.close()
