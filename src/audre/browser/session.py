"""Own synchronous Camoufox contexts in one worker with exclusive persistent storage."""

from __future__ import annotations

from typing import override

from pathlib import Path
import subprocess
from threading import get_ident
from typing import Self

from camoufox.sync_api import NewBrowser
from camoufox.pkgman import launch_path
from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from audre.browser.pacing import PacingPolicy
from audre.browser.page import BrowserPage
from audre.config.settings import BrowserSettings
from audre.domain.errors import AudreError
from audre.storage.locks import FileLease, OwnershipUnavailable


class BrowserWorker:
    """One Playwright driver for all disjoint site contexts owned by this thread."""

    def __init__(self) -> None:
        self._active: bool = False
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


class BrowserSession(BrowserPage):
    """Expose paced synchronous operations, never raw browser handles across workers."""

    _page: Page | None
    _page_generation: int

    def __init__(
        self,
        worker: BrowserWorker,
        directory: Path,
        pacing: PacingPolicy,
        *,
        headless: bool = True,
        settings: BrowserSettings | None = None,
    ) -> None:
        super().__init__(worker, pacing)
        self.driver_owner: BrowserWorker = worker
        self.directory: Path = directory.resolve()
        self.headless: bool = headless
        self.settings: BrowserSettings = settings or BrowserSettings()
        self.storage_lease: FileLease = FileLease(self.directory / ".audre-owner.lock")
        self._context: BrowserContext | None = None

    def __enter__(self) -> Self:
        """Acquire the actual profile/site storage before creating a persistent context."""
        self.worker.check_owner()
        if self._context is not None:
            raise AudreError("Browser session is already open")
        try:
            self.storage_lease.acquire()
        except OwnershipUnavailable as exc:
            raise OwnershipUnavailable("browser storage already owned") from exc
        try:
            if self.traffic is not None:
                self.traffic.acquire()
            self.launch()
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
            self.storage_lease.acquire()
        try:
            if self._context is not None:
                self._context.close()
                self._context, self._page = None, None
            with self.start_native(url) as process:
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
            self.launch()
        except BaseException:
            self.close()
            raise

    def native_command(self, url: str) -> list[str]:
        """Build the direct binary invocation with no generated identity or driver connection."""
        return [str(launch_path()), "--new-instance", "--profile", str(self.directory), url]

    def start_native(self, url: str) -> subprocess.Popen[bytes]:
        """Start only the owned browser and keep raw browser output out of diagnostics."""
        return subprocess.Popen(
            self.native_command(url), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )

    def launch(self) -> None:
        """Match the host OS while leaving canvas selection to Camoufox."""
        identity_os = self.settings.camoufox_os()
        self._context = NewBrowser(
            self.driver_owner.check(),
            persistent_context=True,
            user_data_dir=str(self.directory),
            headless=self.headless,
            humanize=self.pacing.mode == "human",
            os=identity_os,
            service_workers="block",
            offline=self.traffic is not None,
        )
        self._context.set_default_timeout(15_000)
        self._context.set_default_navigation_timeout(45_000)
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._page_generation += 1
        if self.traffic is not None:
            self.traffic.attach(self._context)
            self._context.set_offline(False)

    def relaunch(self, *, headless: bool) -> None:
        """Close/reopen the persistent context while retaining exclusive storage ownership."""
        self.owned_page()
        if self.response_captures:
            raise AudreError("Browser restart requires released response captures")
        if self.failure_capture is not None:
            self.failure_capture.detach()
        if self._context is not None:
            self._context.close()
        self._context, self._page = None, None
        self.headless = headless
        self.launch()

    @override
    def restart(self) -> None:
        """Retain profile ownership and traffic policy after every capture has detached."""
        self.worker.check_owner()
        self.pacing.check()
        self.relaunch(headless=self.headless)

    def close(self) -> None:
        """Close context and release storage ownership even after a browser failure."""
        self.worker.check_owner()
        try:
            if self._context is not None:
                self._context.close()
        finally:
            if self.failure_capture is not None:
                self.failure_capture.detach()
            self._context, self._page = None, None
            self.storage_lease.release()
            if self.traffic is not None:
                self.traffic.close()

    def __exit__(self, *args: object) -> None:
        """Finish the site session without ending other contexts in this worker."""
        self.close()
