"""Quiesce throttled contexts and resume controlled reads through a shared site circuit."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from urllib.parse import urlsplit

from playwright.sync_api import (
    BrowserContext,
    Error as BrowserError,
    Page,
    Request,
    Response,
    Route,
)

from audre.browser.rate_limits import RateLimitEvidence, SiteCooldown
from audre.browser.responses import ResponseBuffer
from audre.domain.contracts import Event, JsonObject
from audre.diagnostics.logging import EventLogging
from audre.domain.errors import AudreError, RateLimitInterrupted


class BrowserTraffic:
    """Serialize site browsers, block background traffic, and retain trusted cooldown evidence."""

    def __init__(
        self,
        circuit: SiteCooldown,
        hostname: str,
        *,
        pause: Callable[[], AbstractContextManager[None]] = nullcontext,
        emit: Callable[[str, JsonObject], None] | None = None,
    ) -> None:
        self.circuit: SiteCooldown = circuit
        self.hostname: str = hostname.removeprefix("www.").lower()
        self.pause: Callable[[], AbstractContextManager[None]] = pause
        self.emit: Callable[[str, JsonObject], None] | None = emit
        self.context: BrowserContext | None = None
        self.pending: bool = False
        self.requests: deque[float] = deque()
        self.active_page: Page | None = None
        self.interrupted_navigation: tuple[Page, str] | None = None
        self.buffers: list[ResponseBuffer] = []
        self.pause_context: AbstractContextManager[None] | None = None
        self.pause_error: AudreError | None = None
        self.pause_started: float = 0.0
        self.routed: bool = False

    def belongs(self, url: str) -> bool:
        """Match the owned site's hosts without treating third-party failures as its quota."""
        host = urlsplit(url).hostname or ""
        return host == self.hostname or host.endswith("." + self.hostname)

    def event(self, operation: str, details: JsonObject) -> None:
        """Report sanitized timing and counts without request URLs or response content."""
        if self.emit is not None:
            self.emit(operation, details)
        else:
            EventLogging.event(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="warning" if operation == "rate_limit.wait" else "info",
                    operation=operation,
                    message=(
                        "Site cooldown"
                        if operation == "rate_limit.wait"
                        else "Site traffic resumed"
                    ),
                    site=self.circuit.site,
                    details=details,
                )
            )

    def acquire(self) -> None:
        """Honor durable site ownership and existing cooldown before launching a browser."""
        with self.pause():
            self.circuit.acquire()
            if self.circuit.state.blocked_until > self.circuit.clock():
                self.event("rate_limit.wait", self.timing())
                self.circuit.wait()
                self.event("rate_limit.resume", self.timing())

    def timing(self) -> JsonObject:
        """Expose the next permitted attempt and escalation without sensitive source metadata."""
        now = self.circuit.clock()
        return {
            "next_attempt_at": datetime.fromtimestamp(
                self.circuit.state.blocked_until, UTC
            ).isoformat(),
            "delay_seconds": max(0, self.circuit.state.blocked_until - now),
            "cooldown_level": self.circuit.state.level,
            "request_count_scope": "current_worker",
            **self.counts(),
        }

    def counts(self) -> JsonObject:
        """Count observed site requests over rolling minute, ten-minute and hour windows."""
        now = self.circuit.clock()
        while self.requests and self.requests[0] < now - 3600:
            self.requests.popleft()
        return {
            f"requests_{seconds}s": sum(instant >= now - seconds for instant in self.requests)
            for seconds in (60, 600, 3600)
        }

    def attach(self, context: BrowserContext) -> None:
        """Observe normal traffic and install a context-wide guard before collection navigation."""
        self.context = context
        self.routed = False
        if self.circuit.state.level:
            self.enforce_routes()
        context.on("request", self.request)
        context.on("response", self.response)

    def enforce_routes(self) -> None:
        """Intercept only during recovery, preserving normal HTTP caching before throttling."""
        if self.context is not None and not self.routed:
            self.context.route("**/*", self.route)
            self.routed = True

    def succeeded(self) -> None:
        """Release recovery interception only after sustained successful navigation."""
        self.circuit.success()
        if self.context is not None and self.routed and not self.circuit.state.level:
            self.context.unroute("**/*", self.route)
            self.routed = False

    def route(self, route: Route) -> None:
        """Stop all new context requests while cooling down, including third-party polling."""
        if self.pending:
            route.abort()
            return
        if self.circuit.state.level:
            try:
                if route.request.frame.page != self.active_page:
                    route.abort()
                    return
            except BrowserError:
                route.abort()
                return
        route.fallback()

    def request(self, request: Request) -> None:
        """Count site traffic without retaining URLs or headers."""
        if self.belongs(request.url) and not self.pending:
            self.requests.append(self.circuit.clock())
            self.counts()

    def response(self, response: Response) -> None:
        """Close the circuit on positive throttling evidence, including successful exhausted quotas."""
        if not self.belongs(response.url):
            return
        evidence = RateLimitEvidence.from_headers(
            self.circuit.site, response.status, response.headers, self.circuit.clock()
        )
        EventLogging.event(
            Event(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="browser.response",
                message="Site response received",
                site=self.circuit.site,
                details={
                    "host": urlsplit(response.url).hostname,
                    "status": response.status,
                    "resource_type": response.request.resource_type,
                    "rate": evidence.model_dump(mode="json", exclude_none=True),
                    "counts": self.counts(),
                },
            )
        )
        if response.status != 429 and not evidence.exhausted:
            return
        if response.request.is_navigation_request():
            frame = response.frame
            if frame == frame.page.main_frame:
                self.interrupted_navigation = (frame.page, response.url)
        self.circuit.trip(evidence, same_round=self.pending)
        first = not self.pending
        self.pending = True
        if first:
            self.pause_started = self.circuit.clock()
            context = self.pause()
            try:
                context.__enter__()
                self.pause_context = context
            except AudreError as exc:
                self.pause_error = exc
        if self.context is not None and first:
            self.context.set_offline(True)
            self.enforce_routes()
        if first:
            self.event(
                "rate_limit.wait", {**self.timing(), "evidence": evidence.model_dump(mode="json")}
            )

    def check(self) -> None:
        """Require read-boundary recovery before more page work or completion evidence."""
        self.circuit.check()
        if self.pause_error is not None:
            raise self.pause_error
        if self.pending:
            raise RateLimitInterrupted()

    def recover(self) -> None:
        """Wait without browser traffic, then permit only this owning worker to resume its read."""
        if not self.pending:
            raise RateLimitInterrupted()
        try:
            if self.interrupted_navigation is not None:
                page, url = self.interrupted_navigation
                try:
                    page.wait_for_url(url, wait_until="commit", timeout=5000)
                except BrowserError:
                    page.evaluate("window.stop()")
                self.interrupted_navigation = None
            if self.active_page is not None:
                try:
                    self.active_page.wait_for_load_state("load", timeout=5000)
                except BrowserError:
                    pass
            self.circuit.wait(self.dispatch_offline_events)
        finally:
            self.end_pause()
        for buffer in self.buffers:
            buffer.reset()
        self.pending = False
        if self.context is not None:
            self.context.set_offline(False)
        self.event(
            "rate_limit.resume",
            {**self.timing(), "excluded_seconds": self.circuit.clock() - self.pause_started},
        )

    def end_pause(self) -> None:
        """Account for the full observed interruption, including browser unwinding and cancellation."""
        context, self.pause_context = self.pause_context, None
        if context is not None:
            context.__exit__(None, None, None)

    def dispatch_offline_events(self) -> None:
        """Drain driver events during long offline waits without issuing source requests."""
        if self.active_page is not None and not self.active_page.is_closed():
            try:
                self.active_page.wait_for_timeout(0)
            except BrowserError:
                pass

    def close(self) -> None:
        """Release the site lease only after the containing browser has closed."""
        self.context = None
        try:
            self.end_pause()
        finally:
            self.circuit.release()
