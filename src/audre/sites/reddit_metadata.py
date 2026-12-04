"""Read subreddit descriptions and exact subscriber counts through the authenticated browser."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from urllib.parse import urlsplit

from pydantic import JsonValue

from audre.domain.errors import AudreError
from audre.domain.interfaces import CollectionBrowserOperations
from audre.domain.targets import TargetMetadata
from audre.sites.metadata import MetadataFields
from audre.sites.reddit_data import RedditTarget
from audre.sites.traversal import TargetDeadline


class RedditMetadata:
    """Use the source's community document because sidebar activity counts are not membership."""

    snapshot: str = """() => {
        const text = document.body.innerText;
        if (text.length > 1048576) throw new Error('Reddit metadata exceeds parsing budget');
        return text;
    }"""

    @classmethod
    def read(
        cls,
        browser: CollectionBrowserOperations,
        target: RedditTarget,
        deadline: TargetDeadline,
    ) -> TargetMetadata:
        """Read the community JSON document in a short-lived page within the owned session."""
        deadline.check()
        with browser.new_page() as document:
            document.navigate(f"{target.url}about.json")
            if document.url != f"{target.url}about.json":
                raise AudreError("Reddit metadata document navigation left the requested community")
            value = document.evaluate(cls.snapshot, timeout_ms=deadline.timeout_ms())
        if not isinstance(value, str):
            raise AudreError("Reddit target metadata document was not recognized")
        try:
            source = json.loads(value)
        except json.JSONDecodeError as exc:
            raise AudreError("Reddit target metadata document is not valid JSON") from exc
        deadline.check()
        return cls.parse(source, target, datetime.now(UTC))

    @staticmethod
    def parse(source: JsonValue, target: RedditTarget, observed_at: datetime) -> TargetMetadata:
        """Require a matching subreddit document and every named field, including explicit nulls."""
        if not isinstance(source, dict) or source.get("kind") != "t5":
            raise AudreError("Reddit target metadata is not a subreddit document")
        data = source.get("data")
        if not isinstance(data, dict):
            raise AudreError("Reddit target metadata data object is missing")
        name = data.get("display_name")
        location = data.get("url")
        if (
            not isinstance(name, str)
            or name.lower() != target.name
            or not isinstance(location, str)
            or urlsplit(location).path.lower().rstrip("/") != f"/r/{target.name}"
            or not isinstance(data.get("name"), str)
            or not str(data["name"]).startswith("t5_")
        ):
            raise AudreError(
                "Reddit target metadata identity does not match the requested community"
            )
        return TargetMetadata(
            target=target.url,
            observed_at=observed_at,
            name=MetadataFields.text(MetadataFields.required(data, "title"), "name", nonempty=True),
            description=MetadataFields.text(
                MetadataFields.required(data, "public_description"), "description"
            ),
            source_created_at=MetadataFields.timestamp(
                MetadataFields.required(data, "created_utc"), "source_created_at"
            ),
            member_count=MetadataFields.count(
                MetadataFields.required(data, "subscribers"), "member_count"
            ),
        )
