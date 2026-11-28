"""Reddit login navigation and positive authenticated account markers."""

from __future__ import annotations

from audre.sites.login import FormLoginSite
from audre.domain.contracts import CollectedRecord, JsonObject
from audre.domain.interfaces import StepContext
from audre.sites.reddit_collection import RedditCollector
from audre.sites.reddit_data import RedditTarget


class Reddit(FormLoginSite):
    """Support the username/password form while leaving SSO and challenges private."""

    name = "reddit"
    home_url = "https://www.reddit.com/"
    login_url = "https://www.reddit.com/login/"
    authenticated_selector = 'shreddit-app[user-logged-in="true"], a[href="/logout/"], a[href="https://www.reddit.com/logout/"]'
    username_selector = 'input[name="username"]:visible'
    password_selector = 'input[name="password"]:visible'
    submit_selector = 'button[type="submit"]:visible'
    challenge_paths = ("/account/sso", "/verify", "/challenge")

    def canonical_target(self, target: str) -> str:
        """Validate subreddit configuration before opening a browser."""
        return RedditTarget(target).url

    def collect(
        self, target: str, settings: JsonObject, context: StepContext
    ) -> list[CollectedRecord]:
        """Read bounded subreddit threads without publishing temporary observations."""
        return RedditCollector(self).collect(target, settings, context)
