"""Reddit login navigation and positive authenticated account markers."""

from __future__ import annotations

from pydantic import BaseModel

from typing import override

from audre.sites.login import FormLoginSite
from audre.domain.contracts import Entity, JsonObject
from audre.domain.interfaces import IdentityResolution, StepContext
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
        return RedditRetrieval(
            self,
            target,
            RedditRetrievalSettings.model_validate(settings),
            TargetReadContext.for_step(entity, self.name, context),
        ).collect()
