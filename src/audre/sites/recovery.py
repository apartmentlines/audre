"""Recover complete read units without replaying completed discussions or hiding source failures."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from time import sleep

from playwright.sync_api import Error as BrowserError

from audre.browser.errors import BrowserFailures
from audre.domain.contracts import Event
from audre.domain.errors import AudreError, ErrorCategory
from audre.domain.interfaces import CollectionBrowserOperations
from audre.sites.traversal import TargetDeadline


class ReadRecovery:
    """Recover failed reads within bounded page and target allowances.

    Callers rebuild page-bound parsers and response capture on each call, retaining
    only completed independent read results. Browser-owned 429 recovery runs
    inside this boundary and never consumes ordinary retry allowances.
    """

    retries_before_restart: int = 2
    retries_per_target: int = 6
    browser_restarts_per_target: int = 2

    def __init__(
        self,
        browser: CollectionBrowserOperations,
        deadline: TargetDeadline,
        check: Callable[[], None],
        emit: Callable[[Event], None],
        *,
        site: str,
        target: str,
        source_id: str,
        fresh_page: bool = True,
    ) -> None:
        self.browser: CollectionBrowserOperations = browser
        self.deadline: TargetDeadline = deadline
        self.check: Callable[[], None] = check
        self.emit: Callable[[Event], None] = emit
        self.site: str = site
        self.target: str = target
        self.source_id: str = source_id
        self.fresh_page: bool = fresh_page

    def run[T](self, operation: Callable[[CollectionBrowserOperations], T]) -> T:
        """Escalate only the incomplete read while sharing finite target-wide allowances."""
        retry = 0
        page_retries = 0
        recovery = "initial"
        while True:
            self.check()
            self.deadline.check()
            try:
                if recovery == "browser_restart":
                    self.browser.restart()
                elif recovery == "fresh_page":
                    self.browser.renew_page()
                self.check()
                self.deadline.check()
                return self.browser.recover_read(lambda: operation(self.browser))
            except (AudreError, BrowserError) as exc:
                error = BrowserFailures.normalize(exc)
                if error.category != ErrorCategory.TRANSIENT:
                    raise
                self.check()
                self.deadline.check()
                restart = (
                    page_retries >= self.retries_before_restart
                    or self.deadline.read_retries >= self.retries_per_target
                ) and self.deadline.browser_restarts < self.browser_restarts_per_target
                if not restart and self.deadline.read_retries >= self.retries_per_target:
                    raise AudreError(
                        f"Read retry allowance exhausted for {self.source_id}: {error}",
                        ErrorCategory.EXHAUSTED,
                    ) from None
                delay = max(
                    2 ** (self.deadline.browser_restarts + 1 if restart else page_retries),
                    error.retry_after or 0,
                )
                if delay >= self.deadline.seconds - self.deadline.elapsed:
                    raise AudreError(
                        f"Read retry cannot fit the remaining target deadline: {error}",
                        ErrorCategory.EXHAUSTED,
                    ) from None
                retry += 1
                if restart:
                    self.deadline.browser_restarts += 1
                    page_retries = 0
                    recovery = "browser_restart"
                else:
                    self.deadline.read_retries += 1
                    page_retries += 1
                    recovery = "fresh_page" if self.fresh_page else "reopen"
                self.emit(
                    Event(
                        occurred_at=datetime.now(UTC),
                        severity="warning",
                        operation="collection.read.retry",
                        message="Retrying incomplete source read",
                        category=error.category,
                        site=self.site,
                        details={
                            "target": self.target,
                            "source_id": self.source_id,
                            "recovery": recovery,
                            "retry": retry,
                            "target_read_retries": self.deadline.read_retries,
                            "target_browser_restarts": self.deadline.browser_restarts,
                            "delay_seconds": delay,
                            "reason": str(error),
                        },
                    )
                )
                until = self.deadline.clock() + delay
                while self.deadline.clock() < until:
                    self.check()
                    self.deadline.check()
                    sleep(min(0.1, max(0, until - self.deadline.clock())))
