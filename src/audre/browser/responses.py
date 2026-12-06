"""Bound transient response reads for source data loaded by normal browser actions."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError, Request, Response

from audre.browser.errors import BrowserFailures, BrowserTransportError
from audre.diagnostics.logging import EventLogging
from audre.domain.contracts import Event
from audre.domain.errors import AudreError, ErrorCategory
from audre.domain.retry import RetryTiming


class ResponseBuffer:
    """Hold only matching response bodies in memory until the owning worker drains them."""

    def __init__(
        self, endpoint: str, check_owner: Callable[[], object], *, max_bytes: int = 16_777_216
    ) -> None:
        if max_bytes <= 0:
            raise ValueError("Response budget must be positive")
        location = urlsplit(endpoint)
        self.endpoint: tuple[str, ...] = location.scheme, location.netloc, location.path
        self.check_owner: Callable[[], object] = check_owner
        self.max_bytes: int = max_bytes
        self._requests: dict[Request, str | None] = {}
        self._size: int = 0
        self._failure: AudreError | None = None

    def started(self, request: Request) -> None:
        """Scope capture to requests begun during this read, in source request order."""
        self.check_owner()
        location = urlsplit(request.url)
        if (location.scheme, location.netloc, location.path) != self.endpoint:
            return
        if self._failure is not None:
            return
        if len(self._requests) >= 128:
            self.reject(AudreError("Collection response budget exceeded"), "request", "budget")
            return
        self._requests[request] = None

    def receive(self, response: Response) -> None:
        """Classify headers immediately without blocking on a still-downloading response body."""
        self.check_owner()
        if response.request not in self._requests or self._failure is not None:
            return
        if failure := self.http_failure(response):
            self.reject(failure, "response", "http_status", status=response.status)

    def finished(self, request: Request) -> None:
        """Read bytes only after download completion and preserve source request ordering."""
        self.check_owner()
        if request not in self._requests or self._failure is not None:
            return
        try:
            response = request.response()
            if request not in self._requests or self._failure is not None:
                return
            if response is None:
                self.reject(
                    BrowserTransportError("missing_response"),
                    "requestfinished",
                    "missing_response",
                )
                return
            self.receive(response)
            if self._failure is not None:
                return
            body = response.body()
            if request not in self._requests or self._failure is not None:
                return
            if self._size + len(body) > self.max_bytes:
                self.reject(
                    AudreError("Collection response budget exceeded"),
                    "requestfinished",
                    "budget",
                )
                return
            self._requests[request] = body.decode("utf-8")
            self._size += len(body)
        except UnicodeError as exc:
            if request in self._requests and self._failure is None:
                self.reject(
                    AudreError("Collection response is not valid UTF-8"),
                    "decode",
                    type(exc).__name__,
                )
        except BrowserError as exc:
            if request not in self._requests or self._failure is not None:
                return
            error = BrowserFailures.normalize(exc)
            self.reject(
                error,
                "requestfinished",
                (
                    error.reason
                    if isinstance(error, BrowserTransportError)
                    else "unknown_browser_error"
                ),
                error_type=type(exc).__name__,
            )

    def failed(self, request: Request) -> None:
        """A failed captured request invalidates this read even when no headers arrived."""
        self.check_owner()
        if request not in self._requests or self._failure is not None:
            return
        reason = BrowserFailures.transport_reason(request.failure or "")
        self.reject(
            (
                BrowserTransportError(reason)
                if reason != "unknown_browser_error"
                else AudreError("Collection request failed (unknown_browser_error)")
            ),
            "requestfailed",
            reason,
        )

    def reject(
        self,
        error: AudreError,
        phase: str,
        reason: str,
        *,
        error_type: str | None = None,
        status: int | None = None,
    ) -> None:
        """Keep a sticky failure and emit payload-free evidence at its original boundary."""
        self._failure = error
        self.clear()
        EventLogging.event(
            Event(
                occurred_at=datetime.now(UTC),
                severity="warning",
                operation="browser.response.failed",
                message=str(error),
                category=error.category,
                details={
                    "phase": phase,
                    "reason": reason,
                    "error_type": error_type,
                    "status": status,
                },
            )
        )

    def drain(self) -> list[str]:
        """Transfer transient source bodies to the owner; failures never become empty success."""
        self.check_owner()
        if self._failure is not None:
            raise self._failure
        bodies: list[str] = []
        for request, body in list(self._requests.items()):
            if body is None:
                break
            bodies.append(body)
            self._size -= len(body.encode("utf-8"))
            del self._requests[request]
        return bodies

    def clear(self) -> None:
        """Drop retained source content without writing page data to diagnostics or disk."""
        self._requests.clear()
        self._size = 0

    def reset(self) -> None:
        """Discard an interrupted capture before a verified read is replayed."""
        self.clear()
        self._failure = None

    @staticmethod
    def http_failure(response: Response) -> AudreError | None:
        """Classify failed navigation and collection responses without exposing their URLs."""
        if response.status < 400:
            return None
        return AudreError(
            f"Browser response failed with HTTP {response.status}",
            (
                ErrorCategory.RATE_LIMIT
                if response.status == 429
                else (ErrorCategory.TRANSIENT if response.status >= 500 else ErrorCategory.HARD)
            ),
            RetryTiming.parse(response.headers.get("retry-after")),
        )
