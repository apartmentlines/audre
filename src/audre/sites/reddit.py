"""Reddit login navigation and positive authenticated account markers."""

from __future__ import annotations

from copy import copy
from datetime import UTC, datetime

from pydantic import BaseModel

from typing import override

from audre.sites.login import FormLoginSite
from audre.diagnostics.logging import EventLogging
from audre.domain.contracts import Entity, Event, JsonObject
from audre.domain.errors import ConfigurationError
from audre.domain.interfaces import CollectionBrowserOperations, IdentityResolution, StepContext
from audre.sites.collection import RecordNormalizer
from audre.domain.retrieval import RedditRetrievalSettings, TargetCollection
from audre.sites.reddit_retrieval import RedditRetrieval
from audre.sites.retrieval import TargetReadContext
from audre.sites.reddit_data import RedditTarget


class Reddit(FormLoginSite):
    """Support the username/password form while leaving SSO and challenges private."""

    name: str = "reddit"
    collection_settings: type[BaseModel] = RedditRetrievalSettings
    home_url: str = "https://www.reddit.com/"
    login_url: str = "https://www.reddit.com/login/"
    authenticated_selector: str = (
        'shreddit-app[user-logged-in="true"], a[href="/logout/"], '
        + 'a[href="https://www.reddit.com/logout/"], '
        + 'body.loggedin:has(form[action$="/logout"][method="post"])'
    )
    username_selector: str = 'input[name="username"]:visible'
    password_selector: str = 'input[name="password"]:visible'
    submit_selector: str = 'button[type="submit"]:visible'
    challenge_paths: tuple[str, ...] = ("/account/sso", "/verify", "/challenge")
    confirm_mature_content: bool = False
    mature_confirmation_selector: str = """button:has-text("Yes, I'm over 18")"""

    @override
    def require_authenticated(
        self, browser: CollectionBrowserOperations, *, timeout_ms: float
    ) -> None:
        """Handle Reddit's normal mature-content confirmation only with explicit authorization."""
        super().require_authenticated(browser, timeout_ms=timeout_ms)
        if not browser.visible(self.mature_confirmation_selector):
            return
        if not self.confirm_mature_content:
            raise ConfigurationError(
                f"Reddit requires mature-content confirmation at {browser.url}. "
                + "An adult account owner must authorize confirm_mature_content = true "
                + "in this plan's collection settings."
            )
        browser.click(self.mature_confirmation_selector)
        browser.wait_until(
            """![...document.querySelectorAll('button')].some(button =>
                button.textContent.trim() === "Yes, I'm over 18" &&
                button.getClientRects().length > 0)""",
            timeout_ms=timeout_ms,
        )
        super().require_authenticated(browser, timeout_ms=timeout_ms)
        EventLogging.event(
            Event(
                occurred_at=datetime.now(UTC),
                severity="info",
                operation="source.mature_content.confirmed",
                message="Reddit mature-content confirmation accepted",
                site=self.name,
            )
        )

    @override
    def validate_entity(self, entity: Entity, identities: IdentityResolution) -> None:
        """Require stable discussion identities and source-node schema metadata."""
        RecordNormalizer(entity, identities).validate_entity()

    @override
    def canonical_target(self, target: str) -> str:
        """Validate subreddit configuration before opening a browser."""
        return RedditTarget(target).url

    @override
    def collect(
        self, target: str, entity: Entity, settings: JsonObject, context: StepContext
    ) -> TargetCollection:
        """Complete both required subreddit feeds without publishing temporary observations."""
        resolved = RedditRetrievalSettings.model_validate(settings)
        site = copy(self)
        site.confirm_mature_content = resolved.confirm_mature_content
        return RedditRetrieval(
            site,
            target,
            resolved,
            TargetReadContext.for_step(entity, self.name, context),
        ).collect()
