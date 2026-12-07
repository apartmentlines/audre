"""Provide paced page operations within one worker-owned authenticated browser context."""

from __future__ import annotations

from collections.abc import Generator

from collections.abc import Callable
from contextlib import contextmanager
import math
from time import monotonic
from datetime import UTC, datetime
from urllib.parse import urlsplit
from typing import Protocol

from playwright.sync_api import Error as BrowserError, Page, Response
from pydantic import JsonValue, TypeAdapter

from audre.browser.pacing import PacingPolicy
from audre.browser.errors import BrowserFailures, BrowserTransportError
from audre.browser.evidence import BrowserActionTrace
from audre.browser.failures import BrowserFailureCapture
from audre.browser.responses import ResponseBuffer
from audre.browser.traffic import BrowserTraffic
from audre.diagnostics.logging import EventLogging
from audre.domain.contracts import Event, JsonObject
from audre.domain.errors import AudreError, RateLimitInterrupted


class PageOwner(Protocol):
    """Validate access to a page without depending on session construction."""

    def check_owner(self) -> None:
        """Reject access outside the owning worker's active thread."""
        ...


class BrowserPage:
    """Retain one page without granting independent profile or browser ownership."""

    def __init__(self, worker: PageOwner, pacing: PacingPolicy, page: Page | None = None) -> None:
        self.worker: PageOwner = worker
        self.pacing: PacingPolicy = pacing
        self._page: Page | None = page
        self.traffic: BrowserTraffic | None = None
        self.trace: BrowserActionTrace | None = None
        self.failure_capture: BrowserFailureCapture | None = None
        self.response_captures: set[ResponseBuffer] = set()
        self._parent: BrowserPage | None = None
        self._page_generation: int = 0

    def recover_read[T](self, operation: Callable[[], T], *, label: str = "read") -> T:
        """Replay only a caller-defined read unit after trusted browser rate-limit evidence."""
        while True:
            try:
                return self._call(operation, label)
            except RateLimitInterrupted:
                if self.traffic is None:
                    raise
                self.traffic.recover()

    def _call[T](self, operation: Callable[[], T], label: str = "read") -> T:
        """Prefer observed throttling over secondary browser errors caused by quiescence."""
        started, error = monotonic(), None
        try:
            if self.traffic is not None:
                self.traffic.check()
            result = operation()
            if self.traffic is not None:
                self.traffic.check()
            return result
        except Exception as exc:
            error = type(exc).__name__
            self.capture_failure(label, error)
            if self.traffic is not None:
                self.traffic.check()
            raise
        finally:
            if self.trace is not None:
                self.trace.record(label, started, error)

    def capture_failure(self, operation: str, error_type: str) -> None:
        """Save passive failure observations before recovery can replace the current document."""
        if self.failure_capture is not None:
            self.failure_capture.failure(operation, error_type)

    def renew_page(self) -> None:
        """Replace a failed page while retaining its authenticated context and site circuit."""
        previous = self.owned_page()
        self.pacing.action("replace page")
        replacement = previous.context.new_page()
        if self.failure_capture is not None:
            self.failure_capture.detach()
        self._page = replacement
        self._page_generation += 1
        self.owned_page()
        previous.close()

    def restart(self) -> None:
        """Ask the session owner to restart, then rebind this secondary page."""
        self.owned_page()
        if self._parent is None:
            raise AudreError("Browser restart requires the owning persistent session")
        self._parent.restart()
        self.owned_page()

    @property
    def page_generation(self) -> int:
        """Identify page replacement so source adapters can restore their verified view."""
        self.owned_page()
        return self._page_generation

    @contextmanager
    def new_page(self) -> Generator[BrowserPage]:
        """Keep a secondary page under the same session, pacing and worker lifetime.

        :return: A page facade sharing authenticated context and cancellation.
        :raises AudreError: If the worker or containing browser is unavailable.
        """
        context = self.owned_page().context
        self.pacing.action("new page")
        page = context.new_page()
        child = BrowserPage(self.worker, self.pacing, page)
        child.traffic = self.traffic
        child.response_captures = self.response_captures
        child._parent = self
        child.trace = self.trace
        if self.failure_capture is not None:
            child.failure_capture = self.failure_capture.fork()
        try:
            yield child
        except Exception as exc:
            child.capture_failure("page", type(exc).__name__)
            raise
        finally:
            self.worker.check_owner()
            try:
                if child._page is not None and not child._page.is_closed():
                    child._page.close()
            finally:
                if child.failure_capture is not None:
                    child.failure_capture.detach()
                child._page = None

    def owned_page(self) -> Page:
        """Check thread ownership and cancellation before every browser operation."""
        self.worker.check_owner()
        self.pacing.check()
        if self._page is None:
            raise AudreError("Browser session is closed")
        if self._parent is not None:
            context = self._parent.owned_page().context
            if self._page.context is not context:
                if self.failure_capture is not None:
                    self.failure_capture.detach()
                self._page = context.new_page()
                self._page_generation += 1
        if self.traffic is not None:
            self.traffic.active_page = self._page
        if self.failure_capture is not None:
            self.failure_capture.attach(self._page)
        return self._page

    @property
    def url(self) -> str:
        """Return the current page location without exposing a Playwright page."""
        return self.owned_page().url

    def navigate(self, url: str) -> None:
        """Navigate with real readiness waits and an optional review pause."""
        metadata: JsonObject = {"host": urlsplit(url).hostname}
        site = self.traffic.circuit.site if self.traffic is not None else None
        EventLogging.event(
            Event(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="browser.navigation",
                message="Browser navigation started",
                site=site,
                details=metadata | {"phase": "started"},
            )
        )
        started = monotonic()
        try:
            self.recover_read(lambda: self._navigate(url), label="navigate")
        except Exception:
            EventLogging.event(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="warning",
                    operation="browser.navigation",
                    message="Browser navigation interrupted",
                    site=site,
                    details=metadata
                    | {"phase": "interrupted", "duration_seconds": monotonic() - started},
                )
            )
            raise
        EventLogging.event(
            Event(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="browser.navigation",
                message="Browser navigation completed",
                site=site,
                details=metadata
                | {"phase": "completed", "duration_seconds": monotonic() - started},
            )
        )

    def _navigate(self, url: str) -> None:
        """Retry the same navigation without unwinding the collector's pending work."""
        page = self.owned_page()
        self.pacing.action("navigate")
        if self.failure_capture is not None:
            self.failure_capture.begin(url)
        navigation_failures: list[AudreError] = []

        def observe(response: Response) -> None:
            """Retain main-frame HTTP failure evidence even if navigation throws."""
            if response.request.is_navigation_request() and response.frame == page.main_frame:
                failure = ResponseBuffer.http_failure(response)
                navigation_failures[:] = [failure] if failure is not None else []

        page.on("response", observe)
        try:
            response = page.goto(url, wait_until="domcontentloaded")
        except BrowserError as exc:
            if navigation_failures:
                raise navigation_failures[-1] from exc
            error = BrowserFailures.normalize(exc)
            if isinstance(error, BrowserTransportError):
                raise error from exc
            raise
        finally:
            page.remove_listener("response", observe)
        if response is not None and (failure := ResponseBuffer.http_failure(response)):
            raise failure
        if self.traffic is not None:
            self.traffic.check()
            self.traffic.succeeded()
        self.pacing.review()

    def click(self, selector: str | Callable[[], str | None]) -> None:
        """Resolve source-bound controls after pacing, then use normal actionability waits."""
        self.owned_page()
        self.pacing.action("click")

        def perform() -> None:
            """Click only a control that remains actionable after pacing."""
            resolved = selector() if callable(selector) else selector
            if resolved is not None:
                self.owned_page().locator(resolved).click()

        self._call(perform, "click")

    def fill(self, selector: str, value: str, *, paced: bool = False) -> None:
        """Enter text without logging values, including private login inputs."""
        page = self.owned_page()
        self.pacing.action("type")
        locator = page.locator(selector)
        if paced and self.pacing.mode == "human":
            self._call(lambda: locator.fill(""), "fill")
            for character in value:
                self.pacing.check()
                self._call(lambda: locator.press_sequentially(character), "type")
                self.pacing.wait("typing interval", 0.04, 0.12)
        else:
            self._call(lambda: locator.fill(value), "fill")

    def text(self, selector: str) -> str:
        """Read a visible element after the library's necessary readiness wait."""
        return self._call(lambda: self.owned_page().locator(selector).inner_text())

    def visible(self, selector: str) -> bool:
        """Check a site's authentication marker without transferring browser objects."""
        return self._call(lambda: self.owned_page().locator(selector).first.is_visible())

    def count(self, selector: str) -> int:
        """Count currently loaded nodes for bounded site-specific traversal."""
        return self._call(lambda: self.owned_page().locator(selector).count())

    def attribute(self, selector: str, name: str) -> str | None:
        """Read a source attribute through the owning worker."""
        return self._call(lambda: self.owned_page().locator(selector).get_attribute(name))

    def wait_visible(self, selector: str, timeout_ms: float = 15_000) -> None:
        """Keep correctness waits active even in fast mode."""
        self._call(
            lambda: self.owned_page()
            .locator(selector)
            .first.wait_for(state="visible", timeout=timeout_ms),
            "wait_visible",
        )

    def scroll(
        self, distance: int, *, selector: str | None = None, timeout_ms: float = 15_000
    ) -> None:
        """Hover an optional source element and deliver paced native wheel input."""
        page = self.owned_page()
        self.pacing.action("scroll")
        if selector is not None:
            self._call(lambda: page.locator(selector).hover(timeout=timeout_ms), "hover")
        remaining = abs(distance)
        direction = 1 if distance >= 0 else -1
        while remaining:
            self.pacing.check()
            amount = (
                min(remaining, self.pacing.random.randint(160, 360))
                if self.pacing.mode == "human"
                else remaining
            )
            self._call(lambda: page.mouse.wheel(0, direction * amount), "scroll")
            remaining -= amount
            if remaining:
                self.pacing.wait("scroll interval", 0.15, 0.4)

    def evaluate(self, expression: str, *, timeout_ms: float = 15_000) -> JsonValue:
        """Read through the rate-limit guard without replaying arbitrary JavaScript."""
        return self._call(lambda: self._evaluate(expression, timeout_ms=timeout_ms), "evaluate")

    def _evaluate(self, expression: str, *, timeout_ms: float) -> JsonValue:
        """Evaluate internal extraction code under a finite browser-side operation timeout."""
        if not math.isfinite(timeout_ms) or timeout_ms <= 0:
            raise ValueError("Browser extraction timeout must be positive and finite")
        handle = self.owned_page().wait_for_function(
            "async () => { const expression = ("
            + expression
            + "); "
            + "const value = await (typeof expression === 'function' ? expression() : expression); "
            + "return {value}; }",
            timeout=timeout_ms,
        )
        try:
            result = handle.json_value()
            if not isinstance(result, dict):
                raise AudreError("Browser extraction returned an invalid result")
            return TypeAdapter(JsonValue).validate_python(result.get("value"))
        finally:
            handle.dispose()

    def wait_until(self, expression: str, timeout_ms: float = 15_000) -> None:
        """Wait for a source readiness condition while dispatching browser response events."""
        handle = self._call(
            lambda: self.owned_page().wait_for_function(expression, timeout=timeout_ms),
            "wait_until",
        )
        handle.dispose()

    @contextmanager
    def capture_responses(
        self, endpoint: str, *, max_bytes: int = 16_777_216
    ) -> Generator[ResponseBuffer]:
        """Observe one endpoint during owned browser actions; never issue independent requests."""
        page = self.owned_page()
        buffer = ResponseBuffer(endpoint, self.worker.check_owner, max_bytes=max_bytes)
        self.response_captures.add(buffer)
        if self.traffic is not None:
            self.traffic.buffers.append(buffer)
        page.on("request", buffer.started)
        page.on("response", buffer.receive)
        page.on("requestfinished", buffer.finished)
        page.on("requestfailed", buffer.failed)
        try:
            yield buffer
        finally:
            page.remove_listener("request", buffer.started)
            page.remove_listener("response", buffer.receive)
            page.remove_listener("requestfinished", buffer.finished)
            page.remove_listener("requestfailed", buffer.failed)
            buffer.clear()
            self.response_captures.remove(buffer)
            if self.traffic is not None:
                self.traffic.buffers.remove(buffer)
