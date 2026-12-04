"""Extract verified group metadata from Facebook's About page source cards."""

from __future__ import annotations

from datetime import UTC, datetime
import json
import re
from urllib.parse import urlsplit

from pydantic import JsonValue

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError
from audre.domain.interfaces import CollectionBrowserOperations
from audre.domain.targets import TargetMetadata
from audre.sites.facebook_data import FacebookData, FacebookTarget
from audre.sites.login import FormLoginSite
from audre.sites.metadata import MetadataFields
from audre.sites.traversal import TargetDeadline


class FacebookMetadata:
    """Validate source card identities before accepting descriptions or exact activity counts."""

    snapshot: str = """() => {
        const scripts = [...document.querySelectorAll('script[type="application/json"]')]
            .map(e => e.textContent)
            .filter(text => text.includes('about_feed_units') || text.includes('group_content_views'));
        if (scripts.reduce((n,s) => n+s.length,0) > 16777216)
            throw new Error('Facebook metadata exceeds parsing budget');
        return scripts;
    }"""

    @classmethod
    def read(
        cls,
        browser: CollectionBrowserOperations,
        site: FormLoginSite,
        target: FacebookTarget,
        deadline: TargetDeadline,
    ) -> TargetMetadata:
        """Read the target's About page before any feed traversal begins."""
        deadline.check()
        browser.navigate(f"{target.url}about")
        site.require_authenticated(browser, timeout_ms=deadline.timeout_ms())
        browser.wait_visible("h1:visible", timeout_ms=deadline.timeout_ms())
        value = browser.evaluate(cls.snapshot, timeout_ms=deadline.timeout_ms())
        deadline.check()
        result = cls.parse(value, target, browser.url, datetime.now(UTC))
        target.identifier = FacebookTarget(result.target).identifier
        return result

    @classmethod
    def parse(
        cls,
        source: JsonValue,
        target: FacebookTarget,
        page_url: str,
        observed_at: datetime,
    ) -> TargetMetadata:
        """Require one About document, a matching group header, and explicit metadata fields."""
        if not isinstance(source, list) or any(not isinstance(item, str) for item in source):
            raise AudreError("Facebook target metadata scripts are not recognized")
        objects: list[JsonObject] = []
        for script in source:
            try:
                objects.extend(FacebookData.objects(json.loads(str(script))))
            except json.JSONDecodeError as exc:
                raise AudreError("Facebook target metadata script is not valid JSON") from exc
        groups = [item for item in objects if "about_feed_units" in item]
        if not groups or any(item != groups[0] for item in groups):
            raise AudreError("Facebook target metadata About document is missing or ambiguous")
        group = groups[0]
        identifier = group.get("id")
        if not isinstance(identifier, str) or not identifier.isdecimal():
            raise AudreError("Facebook target metadata group identity is invalid")
        if target.identifier.isdecimal() and target.identifier != identifier:
            raise AudreError("Facebook target metadata identity does not match the requested group")
        location = urlsplit(page_url)
        allowed = {target.identifier, target.configured_identifier, identifier}
        if (
            location.scheme != "https"
            or location.netloc != "www.facebook.com"
            or location.path.rstrip("/") not in {f"/groups/{value}/about" for value in allowed}
        ):
            raise AudreError("Facebook metadata navigation left the requested group About page")
        headers = [
            item
            for item in objects
            if "group_content_views" in item and item.get("id") == identifier
        ]
        if not headers or any(item.get("name") != headers[0].get("name") for item in headers):
            raise AudreError("Facebook target metadata name header is missing or ambiguous")
        about = cls.card(group, "GroupsAboutFeedAboutCardUnit", identifier)
        activity = cls.card(group, "GroupsAboutFeedActivityCardUnit", identifier)
        description = MetadataFields.required(about, "description_with_entities")
        if isinstance(description, dict):
            description = MetadataFields.required(description, "text")
        members = MetadataFields.required(activity, "group_total_members_info_text")
        if members is not None:
            if (
                not isinstance(members, str)
                or re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+) total members?", members)
                is None
            ):
                raise AudreError("Facebook target metadata member_count is not an exact total")
            members = int(members.split(" ", 1)[0].replace(",", ""))
        return TargetMetadata(
            target=f"https://www.facebook.com/groups/{identifier}/",
            observed_at=observed_at,
            name=MetadataFields.text(
                MetadataFields.required(headers[0], "name"), "name", nonempty=True
            ),
            description=MetadataFields.text(description, "description"),
            source_created_at=MetadataFields.timestamp(
                MetadataFields.required(activity, "created_time"), "source_created_at"
            ),
            member_count=MetadataFields.count(members, "member_count"),
        )

    @staticmethod
    def card(group: JsonObject, typename: str, identifier: str) -> JsonObject:
        """Require a complete typed card for the same source group, never an unrelated nested object."""
        units = group.get("about_feed_units")
        if not isinstance(units, list):
            raise AudreError("Facebook target metadata About cards are not recognized")
        cards = [
            item for item in units if isinstance(item, dict) and item.get("__typename") == typename
        ]
        if len(cards) != 1:
            raise AudreError(
                f"Facebook target metadata required card {typename} is missing or ambiguous"
            )
        value = cards[0].get("group")
        if not isinstance(value, dict) or value.get("id") != identifier:
            raise AudreError(
                f"Facebook target metadata card {typename} has a conflicting group identity"
            )
        return value
