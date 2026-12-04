"""Map verified source discussion schemas without guessing unstored fields."""

from __future__ import annotations

from audre.domain.contracts import StoredRecord
from audre.domain.discussion import DiscussionSchema
from audre.presentation.contracts import Author, PresentedContent, SchemaContext
from audre.presentation.generic import ContentPreview
from audre.presentation.links import PublicLink


class DiscussionAdapter:
    """Reuse the explicitly shared payload shape of Facebook and Reddit starters."""

    def __init__(self, name: str, version: str | tuple[str, ...]) -> None:
        self.name: str = name
        self.versions: tuple[str, ...] = (version,) if isinstance(version, str) else version

    def supports(self, schema: SchemaContext) -> bool:
        """Version alone is insufficient because versions belong to entity namespaces."""
        return schema.schema_version in self.versions and DiscussionSchema.supports(
            schema.payload_schema,
            misplaced_namespace=self.name == "facebook" and schema.schema_version == "2",
        )

    def present(self, record: StoredRecord, schema: SchemaContext) -> PresentedContent:
        """Preserve collected body text, including attachment descriptions and merged titles."""
        kind = record.payload.get("kind")
        body = record.payload.get("content")
        if kind not in ("post", "comment", "reply") or (
            body is not None and not isinstance(body, str)
        ):
            raise ValueError("invalid discussion payload")
        author = record.payload.get("author")
        author_value = None
        if isinstance(author, dict):
            name, url = author.get("name"), author.get("url")
            author_value = Author(
                name=name if isinstance(name, str) else None,
                url=PublicLink.validate(url if isinstance(url, str) else None),
            )
        extra = {
            key: value
            for key, value in record.payload.items()
            if key not in {"kind", "content", "author"}
        }
        return PresentedContent(
            kind=kind,
            body=body,
            author=author_value,
            extra_fields=ContentPreview.fields(extra, schema.field_descriptions),
            notices=(
                ["Content was collected without an available text value."] if body is None else []
            ),
        )
