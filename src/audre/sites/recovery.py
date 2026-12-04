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

    Callers must create fresh parser and response capture state on each call and
    merge results only after the entire read returns. Browser-owned 429 recovery
    runs inside this boundary and never consumes ordinary retry allowances.
    """

    retries_per_read = 2
    retries_per_target = 6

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
        self.browser = browser
        self.deadline = deadline
        self.check = check
        self.emit = emit
        self.site = site
        self.target = target
        self.source_id = source_id
        self.fresh_page = fresh_page

    def run[T](self, operation: Callable[[CollectionBrowserOperations], T]) -> T:
        """Replace failed pages when allowed and report exhausted reads without outer replay."""
        retry = 0
        while True:
            self.check()
            self.deadline.check()
            try:
                if self.fresh_page and retry:
                    self.browser.renew_page()
                return self.browser.recover_read(lambda: operation(self.browser))
            except (AudreError, BrowserError) as exc:
                error = BrowserFailures.normalize(exc)
                if error.category != ErrorCategory.TRANSIENT:
                    raise
                self.check()
                self.deadline.check()
                if (
                    retry >= self.retries_per_read
                    or self.deadline.read_retries >= self.retries_per_target
                ):
                    raise AudreError(
                        f"Read retry allowance exhausted for {self.source_id}: {error}",
                        ErrorCategory.EXHAUSTED,
                    ) from None
                delay = max(2**retry, error.retry_after or 0)
                if delay >= self.deadline.seconds - self.deadline.elapsed:
                    raise AudreError(
                        f"Read retry cannot fit the remaining target deadline: {error}",
                        ErrorCategory.EXHAUSTED,
                    ) from None
                retry += 1
                self.deadline.read_retries += 1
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
                            "recovery": ("fresh_page" if self.fresh_page else "reopen"),
                            "retry": retry,
                            "target_read_retries": self.deadline.read_retries,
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
