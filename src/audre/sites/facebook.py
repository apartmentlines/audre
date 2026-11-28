"""Facebook login navigation and positive authenticated account markers."""

from __future__ import annotations

from audre.sites.login import FormLoginSite
from audre.domain.contracts import CollectedRecord, JsonObject
from audre.domain.interfaces import StepContext
from audre.sites.facebook_collection import FacebookCollector
from audre.sites.facebook_data import FacebookTarget


class Facebook(FormLoginSite):
    """Keep Facebook form/account checks independent of configured group targets."""

    name = "facebook"
    home_url = "https://www.facebook.com/"
    login_url = "https://www.facebook.com/login/"
    authenticated_selector = (
        '[role="button"][aria-label="Your profile"]:visible, '
        '[role="button"][aria-label="Account"]:visible, '
        'button[aria-label="Your profile"]:visible, '
        'button[aria-label="Account"]:visible, '
        ':is(button, [role="button"]):has([aria-label="Your profile"]:visible):visible'
    )
    username_selector = 'input[name="email"]:visible'
    password_selector = 'input[name="pass"]:visible'
    submit_selector = 'button[name="login"]:visible, input[name="login"]:visible'
    challenge_paths = ("/checkpoint", "/two_step_verification", "/recover", "/confirmemail")

    def canonical_target(self, target: str) -> str:
        """Validate group configuration before opening a browser."""
        try:
            return FacebookTarget(target).url
        except ValueError as exc:
            from audre.domain.errors import ConfigurationError

            raise ConfigurationError("Facebook target must be an HTTPS group URL") from exc

    def collect(
        self, target: str, settings: JsonObject, context: StepContext
    ) -> list[CollectedRecord]:
        """Read bounded group threads through the current worker without publishing them."""
        return FacebookCollector(self).collect(target, settings, context)
