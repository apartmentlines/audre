"""Coordinate saved sessions, one credential attempt and verified human assistance."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

from audre.browser.session import BrowserSession
from audre.domain.contracts import Outcome
from audre.domain.interfaces import BrowserOperations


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
    ) -> Outcome:
        """Return verified success or login deferral, retaining the original warning.

        :param notify: Receives stable warning/recovery labels for independent audit events.
        """
        if site.authenticated(browser):
            return Outcome.SUCCEEDED
        if notify:
            notify("authentication_required")
        key = (id(browser), site.name)
        if credentials and key not in self._attempted:
            self._attempted.add(key)
            if site.login(browser, credentials) and site.authenticated(browser):
                if notify:
                    notify("authentication_recovered")
                return Outcome.SUCCEEDED
        if not interactive:
            return Outcome.DEFERRED
        browser.manual_login(site.login_url)
        if not site.authenticated(browser):
            return Outcome.AWAITING_LOGIN
        if notify:
            notify("authentication_recovered")
        return Outcome.SUCCEEDED
