"""Own synchronous Camoufox contexts in one worker with exclusive persistent storage."""

from __future__ import annotations

from pathlib import Path
from collections.abc import Iterator
from contextlib import contextmanager
import subprocess
from threading import get_ident
from typing import Self

from camoufox.sync_api import NewBrowser
from camoufox.pkgman import launch_path
from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright
from pydantic import JsonValue, TypeAdapter

from audre.browser.pacing import PacingPolicy
from audre.browser.responses import ResponseBuffer
from audre.config.settings import BrowserSettings
from audre.domain.errors import AudreError
from audre.storage.locks import FileLease, OwnershipUnavailable


class BrowserWorker:
    """One Playwright driver for all disjoint site contexts owned by this thread."""

    def __init__(self) -> None:
        self._active = False
        self._thread: int | None = None
        self._driver: Playwright | None = None
        self._sessions: list[BrowserSession] = []

    def __enter__(self) -> Self:
        """Claim the worker thread; start the driver when a driven context is needed."""
        if self._active:
            raise AudreError("Browser worker is already open")
        self._thread = get_ident()
        self._active = True
        return self

    def check(self) -> Playwright:
        """Return the synchronous driver on demand after validating worker ownership."""
        self.check_owner()
        if self._driver is None:
            self._driver = sync_playwright().start()
        return self._driver

    def check_owner(self) -> None:
        """Reject cross-thread or closed-worker access without starting a driver."""
        if self._thread != get_ident():
            raise AudreError("Browser operations belong to their creating worker thread")
        if not self._active:
            raise AudreError("Browser worker is closed")

    def session(
        self,
        directory: Path,
        pacing: PacingPolicy | None = None,
        *,
        headless: bool = True,
        settings: BrowserSettings | None = None,
    ) -> BrowserSession:
        """Construct a site session without transferring browser handles to callers."""
        self.check_owner()
        session = BrowserSession(
            self, directory, pacing or PacingPolicy(), headless=headless, settings=settings
        )
        self._sessions.append(session)
        return session

    def __exit__(self, *args: object) -> None:
        """Close every owned context and stop the synchronous driver on exit."""
        self.check_owner()
        driver = self._driver
        failures: list[Exception] = []
        try:
            for session in reversed(self._sessions):
                try:
                    session.close()
                except Exception as exc:
                    failures.append(exc)
        finally:
            try:
                if driver is not None:
                    driver.stop()
            finally:
                self._driver = None
                self._active = False
                self._sessions.clear()
        if failures:
            raise ExceptionGroup("Browser session cleanup failed", failures)


class BrowserSession:
    """Expose paced synchronous operations, never raw browser handles across workers."""

    def __init__(
        self,
        worker: BrowserWorker,
        directory: Path,
        pacing: PacingPolicy,
        *,
        headless: bool = True,
        settings: BrowserSettings | None = None,
    ) -> None:
        self.worker = worker
        self.directory = directory.resolve()
        self.pacing = pacing
        self.headless = headless
        self.settings = settings or BrowserSettings()
        self._lease = FileLease(self.directory / ".audre-owner.lock")
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    def __enter__(self) -> Self:
        """Acquire the actual profile/site storage before creating a persistent context."""
        self.worker.check_owner()
        if self._context is not None:
            raise AudreError("Browser session is already open")
        try:
            self._lease.acquire()
        except OwnershipUnavailable as exc:
            raise OwnershipUnavailable("browser storage already owned") from exc
        try:
            self._launch()
        except BaseException:
            self.close()
            raise
        return self

    def manual_login(self, url: str) -> None:
        """Run native login and reopen headlessly, retaining ownership until session close.

        :param url: Site-owned login URL opened directly by the standalone binary.
        :raises AudreError: If the native browser exits unsuccessfully.
        """
        self.worker.check_owner()
        if self._context is None:
            self._lease.acquire()
        try:
            if self._context is not None:
                self._context.close()
                self._context, self._page = None, None
            with self._start_native(url) as process:
                try:
                    while True:
                        self.pacing.check()
                        try:
                            code = process.wait(timeout=0.5)
                            break
                        except subprocess.TimeoutExpired:
                            continue
                except BaseException:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=10)
                    raise
            if code != 0:
                raise AudreError(f"Standalone browser exited with status {code}")
            self.headless = True
            self._launch()
        except BaseException:
            self.close()
            raise

    def _native_command(self, url: str) -> list[str]:
        """Build the direct binary invocation with no generated identity or driver connection."""
        return [str(launch_path()), "--new-instance", "--profile", str(self.directory), url]

    def _start_native(self, url: str) -> subprocess.Popen[bytes]:
        """Start only the owned browser and keep raw browser output out of diagnostics."""
        return subprocess.Popen(
            self._native_command(url), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )

    def _launch(self) -> None:
        """Match the host OS while leaving canvas selection to Camoufox."""
        identity_os = self.settings.camoufox_os()
        self._context = NewBrowser(
            self.worker.check(),
            persistent_context=True,
            user_data_dir=str(self.directory),
            headless=self.headless,
            humanize=self.pacing.mode == "human",
            os=identity_os,
        )
        self._context.set_default_timeout(15_000)
        self._context.set_default_navigation_timeout(45_000)
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()

    def _owned_page(self) -> Page:
        """Check thread ownership and cancellation before every browser operation."""
        self.worker.check_owner()
        self.pacing.check()
        if self._page is None:
            raise AudreError("Browser session is closed")
        return self._page

    @property
    def url(self) -> str:
        """Return the current page location without exposing a Playwright page."""
        return self._owned_page().url

    def navigate(self, url: str) -> None:
        """Navigate with real readiness waits and an optional review pause."""
        page = self._owned_page()
        self.pacing.action("navigate")
        response = page.goto(url, wait_until="domcontentloaded")
        if response is not None and (failure := ResponseBuffer.http_failure(response)):
            raise failure
        self.pacing.review()

    def click(self, selector: str) -> None:
        """Use Camoufox cursor humanization and Playwright actionability waits."""
        page = self._owned_page()
        self.pacing.action("click")
        page.locator(selector).click()

    def fill(self, selector: str, value: str, *, paced: bool = False) -> None:
        """Enter text without logging values, including private login inputs."""
        page = self._owned_page()
        self.pacing.action("type")
        locator = page.locator(selector)
        if paced and self.pacing.mode == "human":
            locator.fill("")
            for character in value:
                self.pacing.check()
                locator.press_sequentially(character)
                self.pacing.wait("typing interval", 0.04, 0.12)
        else:
            locator.fill(value)

    def text(self, selector: str) -> str:
        """Read a visible element after the library's necessary readiness wait."""
        return self._owned_page().locator(selector).inner_text()

    def visible(self, selector: str) -> bool:
        """Check a site's authentication marker without transferring browser objects."""
        return self._owned_page().locator(selector).first.is_visible()

    def count(self, selector: str) -> int:
        """Count currently loaded nodes for bounded site-specific traversal."""
        return self._owned_page().locator(selector).count()

    def attribute(self, selector: str, name: str) -> str | None:
        """Read a source attribute through the owning worker."""
        return self._owned_page().locator(selector).get_attribute(name)

    def wait_visible(self, selector: str, timeout_ms: float = 15_000) -> None:
        """Keep correctness waits active even in fast mode."""
        self._owned_page().locator(selector).first.wait_for(state="visible", timeout=timeout_ms)

    def scroll(self, distance: int) -> None:
        """Use bounded variable wheel increments in human mode, one wheel input in fast mode."""
        page = self._owned_page()
        self.pacing.action("scroll")
        remaining = abs(distance)
        direction = 1 if distance >= 0 else -1
        while remaining:
            self.pacing.check()
            amount = (
                min(remaining, self.pacing.random.randint(160, 360))
                if self.pacing.mode == "human"
                else remaining
            )
            page.mouse.wheel(0, direction * amount)
            remaining -= amount
            if remaining:
                self.pacing.wait("scroll interval", 0.15, 0.4)

    def evaluate(self, expression: str) -> JsonValue:
        """Evaluate internal site extraction code; this is not an unrestricted model tool."""
        return TypeAdapter(JsonValue).validate_python(self._owned_page().evaluate(expression))

    def wait_until(self, expression: str, timeout_ms: float = 15_000) -> None:
        """Wait for a source readiness condition while dispatching browser response events."""
        handle = self._owned_page().wait_for_function(expression, timeout=timeout_ms)
        handle.dispose()

    @contextmanager
    def capture_responses(
        self, endpoint: str, *, max_bytes: int = 16_777_216
    ) -> Iterator[ResponseBuffer]:
        """Observe one endpoint during owned browser actions; never issue independent requests."""
        page = self._owned_page()
        buffer = ResponseBuffer(endpoint, self.worker.check_owner, max_bytes=max_bytes)
        page.on("response", buffer.receive)
        try:
            yield buffer
        finally:
            page.remove_listener("response", buffer.receive)
            buffer.clear()

    def relaunch(self, *, headless: bool) -> None:
        """Close/reopen the persistent context while retaining exclusive storage ownership."""
        self._owned_page()
        if self._context is not None:
            self._context.close()
        self._context, self._page = None, None
        self.headless = headless
        self._launch()

    def close(self) -> None:
        """Close context and release storage ownership even after a browser failure."""
        self.worker.check_owner()
        try:
            if self._context is not None:
                self._context.close()
        finally:
            self._context, self._page = None, None
            self._lease.release()

    def __exit__(self, *args: object) -> None:
        """Finish the site session without ending other contexts in this worker."""
        self.close()
