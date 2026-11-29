"""Implement conservative positive login checks and one-shot credential forms."""

from __future__ import annotations

from datetime import UTC, datetime
from audre.diagnostics.logging import EventLogging
from audre.domain.contracts import Event
from abc import ABC, abstractmethod
from collections.abc import Mapping
from urllib.parse import urlsplit

from playwright.sync_api import TimeoutError as BrowserTimeout

from audre.domain.contracts import Entity, JsonObject
from audre.domain.interfaces import (
    BrowserOperations,
    CollectionBrowserOperations,
    IdentityResolution,
    StepContext,
)
from audre.domain.errors import AuthenticationRequired
from audre.domain.retrieval import TargetCollection
from pydantic import BaseModel


class FormLoginSite(ABC):
    """Share form handling while leaving site-specific markers in explicit modules."""

    name: str
    home_url: str
    login_url: str
    authenticated_selector: str
    username_selector: str
    password_selector: str
    submit_selector: str
    challenge_paths: tuple[str, ...] = ()
    collection_settings: type[BaseModel]

    @abstractmethod
    def validate_entity(self, entity: Entity, identities: IdentityResolution) -> None:
        """Validate the source's payload and identity contract before browsing."""

    @abstractmethod
    def canonical_target(self, target: str) -> str:
        """Validate configured collection scope without accessing a website."""

    def authenticated(self, browser: BrowserOperations) -> bool:
        """Require an account-only marker on the site's origin, never just a missing form."""
        location = urlsplit(browser.url)
        expected = urlsplit(self.home_url)
        if (location.scheme, location.netloc) != (expected.scheme, expected.netloc):
            browser.navigate(self.home_url)
            location = urlsplit(browser.url)
        if (location.scheme, location.netloc) != (expected.scheme, expected.netloc):
            return False
        if any(path in location.path for path in self.challenge_paths):
            return False
        try:
            browser.wait_visible(self.authenticated_selector, timeout_ms=3_000)
        except BrowserTimeout:
            return False
        location = urlsplit(browser.url)
        return (
            (location.scheme, location.netloc) == (expected.scheme, expected.netloc)
            and not any(path in location.path for path in self.challenge_paths)
            and browser.visible(self.authenticated_selector)
        )

    def open_login(self, browser: BrowserOperations) -> None:
        """Open the official login flow without needing collection targets."""
        browser.navigate(self.login_url)

    def require_authenticated(
        self, browser: CollectionBrowserOperations, *, timeout_ms: float
    ) -> None:
        """Require positive session evidence or an explicit source request for authentication."""
        if self.authenticated(browser):
            return
        if not self.login_requested(browser):
            try:
                browser.wait_visible(
                    f"{self.authenticated_selector}, {self.password_selector}",
                    timeout_ms=timeout_ms,
                )
            except BrowserTimeout:
                if not self.login_requested(browser):
                    raise
            if self.authenticated(browser):
                return
            if not self.login_requested(browser):
                raise BrowserTimeout("Source authentication readiness remains unverified")
        raise AuthenticationRequired(
            f"{self.name.capitalize()} session requires login", site=self.name
        )

    def login_requested(self, browser: BrowserOperations) -> bool:
        """Distinguish a visible credential form or challenge from an incomplete source rendering."""
        location = urlsplit(browser.url)
        expected = urlsplit(self.home_url)
        if (location.scheme, location.netloc) != (expected.scheme, expected.netloc):
            return False
        login_path = urlsplit(self.login_url).path.rstrip("/")
        return (
            any(path in location.path for path in self.challenge_paths)
            or location.path.rstrip("/") == login_path
            or browser.visible(self.password_selector)
        )

    def login(self, browser: BrowserOperations, credentials: Mapping[str, str]) -> bool:
        """Submit supported credentials once; challenges/rejections require a person."""
        if not credentials.get("username") or not credentials.get("password"):
            return False
        self.open_login(browser)
        try:
            browser.wait_visible(self.username_selector, timeout_ms=5_000)
            browser.wait_visible(self.password_selector, timeout_ms=5_000)
            browser.fill(self.username_selector, credentials["username"], paced=True)
            browser.fill(self.password_selector, credentials["password"], paced=True)
            browser.click(self.submit_selector)
            browser.wait_visible(self.authenticated_selector, timeout_ms=10_000)
        except BrowserTimeout:
            EventLogging.event(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="warning",
                    operation="login.credentials.unverified",
                    message="Credential attempt needs human verification",
                    site=self.name,
                )
            )
            return False
        return self.authenticated(browser)

    @abstractmethod
    def collect(
        self, target: str, entity: Entity, settings: JsonObject, context: StepContext
    ) -> TargetCollection:
        """Collect temporary records using the concrete site's navigation and source mapping."""
