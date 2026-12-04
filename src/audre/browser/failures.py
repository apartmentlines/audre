"""Observe bounded browser failure evidence before navigation without retaining payloads."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import re
from time import monotonic
from typing import Literal
from urllib.parse import unquote, urlsplit

from playwright.sync_api import ConsoleMessage, Error, Frame, Page, Request, Response

from audre.diagnostics.logging import EventLogging
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Event, JsonObject

CaptureEvent = Literal[
    "request",
    "response",
    "requestfinished",
    "requestfailed",
    "pageerror",
    "console",
    "domcontentloaded",
    "load",
    "framenavigated",
]


@dataclass
class PendingRequest:
    """Retain only sanitized request identity, timing and response status."""

    identifier: int
    endpoint: str
    resource_type: str
    started: float
    status: int | None = None

    def document(self, now: float) -> JsonObject:
        """Distinguish waiting for headers from waiting for a response to finish."""
        return {
            "id": self.identifier,
            "endpoint": self.endpoint,
            "resource_type": self.resource_type,
            "age_seconds": max(0.0, now - self.started),
            "status": self.status,
            "phase": "awaiting_response" if self.status is None else "receiving_response",
        }


class BrowserFailureCapture:
    """Keep passive per-navigation evidence and persist it before failed operations unwind."""

    resource_types: frozenset[str] = frozenset({"document", "script", "stylesheet", "xhr", "fetch"})
    urls: re.Pattern[str] = re.compile(r"""(?:https?://|/)[^\s<>"']+""")
    input_limit: int = 16_384

    def __init__(
        self,
        redactor: SecretRedactor,
        site: str,
        *,
        limit: int = 64,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if limit < 1:
            raise ValueError("Browser failure capture limit must be positive")
        self.redactor: SecretRedactor = redactor
        self.site: str = site
        self.limit: int = limit
        self.clock: Callable[[], float] = clock
        self.page: Page | None = None
        self.listeners: list[tuple[CaptureEvent, Callable[..., None]]] = []
        self.pending: dict[Request, PendingRequest] = {}
        self.errors: deque[JsonObject] = deque(maxlen=limit)
        self.endpoint: str = ""
        self.started: float = clock()
        self.request_count: int = 0
        self.dropped_requests: int = 0
        self.dropped_errors: int = 0
        self.capture_errors: int = 0
        self.dom_ready: bool = False
        self.loaded: bool = False
        self.committed: bool = False

    def fork(self) -> BrowserFailureCapture:
        """Give a child page independent evidence with the same redaction and bounds."""
        return BrowserFailureCapture(self.redactor, self.site, limit=self.limit, clock=self.clock)

    def safe_url(self, value: str) -> str:
        """Keep HTTP origin/path while removing userinfo, queries, fragments and known secrets."""
        if len(value) > self.input_limit:
            return "[oversized URL]"
        try:
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https", ""}:
                return "[non-HTTP URL]"
            origin = ""
            if parsed.hostname:
                host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
                origin = (f"{parsed.scheme}:" if parsed.scheme else "") + "//" + host
                if parsed.port is not None:
                    origin += f":{parsed.port}"
            path = self.redactor.text(unquote(parsed.path))
            return self.redactor.text(origin + path)[:512]
        except ValueError:
            return "[invalid URL]"

    def text(self, value: str, limit: int = 1024) -> str:
        """Sanitize complete bounded inputs before truncating diagnostic messages."""
        if len(value) > self.input_limit:
            return "[message exceeds capture limit]"
        value = self.urls.sub(lambda match: self.safe_url(match[0]), value)
        return self.redactor.text(value)[:limit]

    def attach(self, page: Page) -> None:
        """Install passive listeners before any managed navigation on this page."""
        if self.page is page:
            return
        self.detach()
        self.page = page
        handlers: tuple[tuple[CaptureEvent, Callable[..., None]], ...] = (
            ("request", self.request),
            ("response", self.response),
            ("requestfinished", self.finished),
            ("requestfailed", self.failed_request),
            ("pageerror", self.javascript_error),
            ("console", self.console),
            ("domcontentloaded", self.dom_content_loaded),
            ("load", self.load),
            ("framenavigated", self.frame_navigated),
        )
        for event, callback in handlers:
            self.listen(event, callback)

    def listen(self, event: CaptureEvent, callback: Callable[..., None]) -> None:
        """Contain observer errors so diagnostic callbacks cannot interrupt browser operations."""

        def guarded(*args: object) -> None:
            try:
                callback(*args)
            except Exception:
                self.capture_errors += 1

        if self.page is not None:
            self.page.on(event, guarded)
            self.listeners.append((event, guarded))

    def detach(self) -> None:
        """Release listeners and request handles when the owning page closes or is replaced."""
        if self.page is not None:
            for event, callback in self.listeners:
                self.page.remove_listener(event, callback)
        self.listeners.clear()
        self.page = None
        self.pending.clear()
        self.errors.clear()

    def begin(self, url: str) -> None:
        """Limit evidence to the new navigation rather than unrelated earlier documents."""
        self.endpoint = self.safe_url(url)
        self.started = self.clock()
        self.pending.clear()
        self.errors.clear()
        self.request_count = self.dropped_requests = self.dropped_errors = self.capture_errors = 0
        self.dom_ready = self.loaded = self.committed = False

    def request(self, request: Request) -> None:
        """Track relevant request lifetimes without inspecting headers or payloads."""
        if request.resource_type not in self.resource_types:
            return
        self.request_count += 1
        if len(self.pending) >= self.limit:
            self.dropped_requests += 1
            return
        self.pending[request] = PendingRequest(
            self.request_count, self.safe_url(request.url), request.resource_type, self.clock()
        )

    def response(self, response: Response) -> None:
        """Record HTTP errors separately from transport failures, without reading response bodies."""
        observed = self.pending.get(response.request)
        if observed is not None:
            observed.status = response.status
            if response.status >= 400:
                self.record({"kind": "http_error", **observed.document(self.clock())})

    def finished(self, request: Request) -> None:
        """Remove completed requests so background history cannot appear outstanding."""
        self.pending.pop(request, None)

    def failed_request(self, request: Request) -> None:
        """Retain transport failure evidence after removing the request from the pending set."""
        observed = self.pending.pop(request, None)
        if observed is not None:
            self.record(
                {
                    "kind": "request_failed",
                    **observed.document(self.clock()),
                    "failure": self.text(request.failure or "Unknown transport failure"),
                }
            )

    def javascript_error(self, error: Error) -> None:
        """Retain bounded redacted JavaScript messages and stack locations."""
        if not self.committed:
            return
        self.record(
            {
                "kind": "javascript_error",
                "name": self.text(error.name or "Error", 128),
                "message": self.text(error.message),
                "stack": self.text(error.stack or ""),
            }
        )

    def console(self, message: ConsoleMessage) -> None:
        """Read only console error text and location, leaving argument objects untouched."""
        if self.committed and message.type == "error":
            location = message.location
            self.record(
                {
                    "kind": "console_error",
                    "message": self.text(message.text),
                    "endpoint": self.safe_url(str(location.get("url", ""))),
                    "line": location.get("lineNumber"),
                    "column": location.get("columnNumber"),
                }
            )

    def dom_content_loaded(self, page: Page) -> None:
        """Record document readiness independently from completion of its resources."""
        del page
        if self.committed:
            self.dom_ready = True

    def load(self, page: Page) -> None:
        """Record the load event without treating it as application readiness."""
        del page
        if self.committed:
            self.loaded = True

    def frame_navigated(self, frame: Frame) -> None:
        """Accept runtime events once the new main document replaces the outgoing page."""
        if self.page is not None and frame is self.page.main_frame:
            self.committed = True

    def record(self, error: JsonObject) -> None:
        """Keep a bounded tail with timestamps and explicit truncation counts."""
        if len(self.errors) == self.limit:
            self.dropped_errors += 1
        self.errors.append({"occurred_at": datetime.now(UTC).isoformat(), **error})

    def document(self, operation: str, error_type: str) -> JsonObject:
        """Snapshot cached observations without evaluating JavaScript on a potentially stuck page."""
        now = self.clock()
        return {
            "format": "audre.browser-failure.v1",
            "operation": operation,
            "error_type": error_type,
            "endpoint": self.endpoint,
            "elapsed_seconds": max(0.0, now - self.started),
            "document_committed": self.committed,
            "dom_content_loaded": self.dom_ready,
            "load_event": self.loaded,
            "errors": list(self.errors),
            "pending_requests": [item.document(now) for item in self.pending.values()],
            "dropped_errors": self.dropped_errors,
            "dropped_requests": self.dropped_requests,
            "capture_errors": self.capture_errors,
        }

    def failure(self, operation: str, error_type: str) -> None:
        """Persist evidence immediately; diagnostic failures preserve the original operation outcome."""
        if self.page is None:
            return
        try:
            details = self.document(operation, error_type)
            details["page_health"] = self.health()
            EventLogging.event(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="warning",
                    operation="browser.failure",
                    message="Browser failure evidence captured",
                    site=self.site,
                    details=details,
                )
            )
        except Exception:
            self.capture_errors += 1

    def health(self) -> JsonObject:
        """Capture bounded readiness facts without page text, inputs or source payloads."""
        if self.page is None or self.page.is_closed():
            return {"available": False}
        try:
            handle = self.page.wait_for_function(
                """() => ({
                available: true,
                ready_state: document.readyState,
                performance_available: typeof performance === 'object' && performance !== null,
                body_has_text: !!document.body?.innerText.trim(),
                visible_surfaces: [...document.querySelectorAll('main,[role="main"],[role="feed"],[role="dialog"]')]
                    .filter(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden').length
            })""",
                timeout=250,
            )
            try:
                value = handle.json_value()
                return value if isinstance(value, dict) else {"available": False}
            finally:
                handle.dispose()
        except Error:
            return {"available": False}
