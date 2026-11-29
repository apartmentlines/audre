"""Facebook login navigation and positive authenticated account markers."""

from __future__ import annotations

from audre.sites.login import FormLoginSite
from audre.domain.contracts import Entity, JsonObject
from audre.domain.interfaces import IdentityResolution, StepContext
from audre.sites.collection import RecordNormalizer
from audre.domain.retrieval import FacebookRetrievalSettings, TargetCollection
from audre.sites.facebook_retrieval import FacebookRetrieval
from audre.sites.retrieval import TargetReadContext
from audre.sites.facebook_data import FacebookTarget


class Facebook(FormLoginSite):
    """Keep Facebook form/account checks independent of configured group targets."""

    name = "facebook"
    collection_settings = FacebookRetrievalSettings
    home_url = "https://www.facebook.com/"
    login_url = "https://www.facebook.com/login/"
    authenticated_selector = (
        '[role="button"][aria-label="Your profile"]:visible, '
        '[role="button"][aria-label="Account"]:visible, '
        'button[aria-label="Your profile"]:visible, '
        'button[aria-label="Account"]:visible, '
        ':is(button, [role="button"])[aria-label="Account, your profile"]:visible, '
        ':is(button, [role="button"]):has([aria-label="Your profile"]:visible):visible'
    )
    username_selector = 'input[name="email"]:visible'
    password_selector = 'input[name="pass"]:visible'
    submit_selector = 'button[name="login"]:visible, input[name="login"]:visible'
    challenge_paths = ("/checkpoint", "/two_step_verification", "/recover", "/confirmemail")

    def validate_entity(self, entity: Entity, identities: IdentityResolution) -> None:
        """Require stable discussion identities and source-node schema metadata."""
        RecordNormalizer(entity, identities).validate_entity()

    def canonical_target(self, target: str) -> str:
        """Validate group configuration before opening a browser."""
        try:
            return FacebookTarget(target).url
        except ValueError as exc:
            from audre.domain.errors import ConfigurationError

            raise ConfigurationError("Facebook target must be an HTTPS group URL") from exc

    def collect(
        self, target: str, entity: Entity, settings: JsonObject, context: StepContext
    ) -> TargetCollection:
        """Complete both required group passes through the current owned browser."""
        return FacebookRetrieval(
            self,
            target,
            FacebookRetrievalSettings.model_validate(settings),
            TargetReadContext.for_step(entity, self.name, context),
        ).collect()
