"""Bridge selected Python logger records into the explicitly bound event sink."""

from __future__ import annotations

from collections.abc import Generator
from typing import override


from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
import logging
import sys
import traceback

from audre.domain.contracts import Event, JsonObject
from audre.domain.interfaces import EventSink
from audre.domain.severity import Severity
from audre.diagnostics.redaction import RedactingFilter, SecretRedactor


class EventLogging:
    """Bind logging scope explicitly; executor workers must bind their own sink."""

    sink: ContextVar[EventSink | None] = ContextVar("audre_event_sink", default=None)
    emitting: ContextVar[bool] = ContextVar("audre_event_emitting", default=False)

    @classmethod
    @contextmanager
    def bind(cls, sink: EventSink | None) -> Generator[None]:
        """Select event recording or console fallback, restoring the caller on exit."""
        token = cls.sink.set(sink)
        try:
            yield
        finally:
            cls.sink.reset(token)

    @classmethod
    def event(cls, event: Event) -> None:
        """Emit structured application activity through the active explicit context."""
        sink = cls.sink.get()
        if sink is not None:
            sink.emit(event)
        else:
            logging.getLogger("audre.activity").log(Severity(event.severity).rank, event.message)


class EventLogHandler(logging.Handler):
    """Persist bound library records once, with a safe pre-initialization fallback."""

    def __init__(self, redactor: SecretRedactor, fallback: logging.Handler, debug: bool) -> None:
        super().__init__()
        self.redactor: SecretRedactor = redactor
        self.fallback: logging.Handler = fallback
        self.minimum: int = logging.DEBUG if debug else logging.INFO

    @override
    def handle(self, record: logging.LogRecord) -> bool:
        """Do not hold a shared handler lock across independent worker transactions."""
        if not self.filter(record):
            return False
        self.emit(record)
        return True

    @override
    def emit(self, record: logging.LogRecord) -> None:
        """Translate selected records without recursively reporting storage failures."""
        if EventLogging.emitting.get():
            self.emergency("Recursive diagnostic logging was suppressed")
            return
        sink = EventLogging.sink.get()
        if sink is None:
            if record.levelno >= self.minimum:
                self.fallback.handle(record)
            return
        token = EventLogging.emitting.set(True)
        try:
            details: JsonObject = {"logger": self.redactor.text(record.name)}
            if record.exc_info:
                details["exception"] = self.redactor.text(
                    "".join(traceback.format_exception(*record.exc_info))
                )
            elif record.exc_text:
                details["exception"] = self.redactor.text(record.exc_text)
            sink.emit(
                Event.model_validate(
                    {
                        "occurred_at": datetime.now(UTC),
                        "severity": Severity.from_logging(record.levelno).value,
                        "operation": "library.log",
                        "message": self.redactor.text(record.getMessage()),
                        "details": details,
                    }
                )
            )
        except Exception:
            self.emergency("Could not persist a diagnostic log event")
            raise
        finally:
            EventLogging.emitting.reset(token)

    def emergency(self, message: str) -> None:
        """Write a minimal safe infrastructure notice without invoking logging."""
        try:
            sys.stderr.write(f"ERROR audre.diagnostics: {self.redactor.text(message)}\n")
            sys.stderr.flush()
        except OSError, ValueError:
            pass

    @override
    def close(self) -> None:
        """Release the fallback handler with the bridge."""
        self.fallback.close()
        super().close()


class LoggingSetup:
    """Configure one redacted AUDRE log handler without collecting secret configuration."""

    @staticmethod
    def configure(debug: bool, redactor: SecretRedactor) -> None:
        """Replace AUDRE handlers when each shell command resolves its credentials."""
        logger = logging.getLogger("audre")
        for existing in logger.handlers:
            existing.close()
        handler = logging.StreamHandler()
        handler.addFilter(RedactingFilter(redactor))
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        logger.handlers = [EventLogHandler(redactor, handler, debug)]
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
