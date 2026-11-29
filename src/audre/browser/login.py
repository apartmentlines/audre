"""Coordinate saved sessions, one credential attempt and verified human assistance."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import Protocol

from audre.browser.session import BrowserSession
from audre.domain.contracts import Outcome
from audre.domain.interfaces import BrowserOperations
from audre.domain.errors import RateLimitInterrupted


class LoginSite(Protocol):
    """Leave website-specific authentication checks and navigation in the site module."""

    name: str
    login_url: str

    def authenticated(self, browser: BrowserOperations) -> bool:
        """Verify a positive authenticated marker rather than merely absence of a login form."""
        ...

    def login(self, browser: BrowserOperations, credentials: Mapping[str, str]) -> bool:
        """Attempt supported credentials once and verify the resulting session."""
        ...


class LoginAssistance:
    """Defer unattended work immediately; keep interactive recovery in the active process."""

    def __init__(self) -> None:
        self._attempted: set[tuple[int, str]] = set()

    def ensure(
        self,
        site: LoginSite,
        browser: BrowserSession,
        credentials: Mapping[str, str],
        *,
        interactive: bool,
        notify: Callable[[str], None] | None = None,
        manual_handoff: Callable[[], AbstractContextManager[object]] | None = None,
    ) -> Outcome:
        """Return verified success or login deferral, retaining the original warning.

        :param notify: Receives stable warning/recovery labels for independent audit events.
        """
        if self.verified(site, browser):
            return Outcome.SUCCEEDED
        if notify:
            notify("authentication_required")
        key = (id(browser), site.name)
        if credentials and key not in self._attempted:
            self._attempted.add(key)
            if self.credentials_once(site, browser, credentials):
                if notify:
                    notify("authentication_recovered")
                return Outcome.SUCCEEDED
        if not interactive:
            return Outcome.DEFERRED
        with manual_handoff() if manual_handoff is not None else nullcontext():
            browser.manual_login(site.login_url)
        if not self.verified(site, browser):
            return Outcome.AWAITING_LOGIN
        if notify:
            notify("authentication_recovered")
        return Outcome.SUCCEEDED

    @staticmethod
    def verified(site: LoginSite, browser: BrowserSession, *, reload: bool = False) -> bool:
        """Resume only the read-only session check after trusted throttling evidence."""
        revisit = reload

        def read() -> bool:
            nonlocal revisit
            navigate, revisit = revisit, True
            if navigate:
                browser.navigate(site.login_url)
            return site.authenticated(browser)

        return browser.recover_read(read)

    def credentials_once(
        self, site: LoginSite, browser: BrowserSession, credentials: Mapping[str, str]
    ) -> bool:
        """After an interrupted submission, cool down and verify without submitting again."""
        try:
            if not site.login(browser, credentials):
                return False
        except RateLimitInterrupted:
            return self.verified(site, browser, reload=True)
        return self.verified(site, browser)
