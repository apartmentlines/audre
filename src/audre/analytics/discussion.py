"""Classify observed discussion kinds without invoking presentation formatters."""

from __future__ import annotations

from audre.domain.contracts import StoredRecord
from audre.domain.discussion import DiscussionSchema
from audre.presentation.contracts import RecordKind, SchemaContext


class DiscussionProvider:
    """Supply independent classification for a registered starter schema version."""

    def __init__(self, name: str, version: str | tuple[str, ...]) -> None:
        self.name: str = name
        self.versions: tuple[str, ...] = (version,) if isinstance(version, str) else version

    def supports(self, schema: SchemaContext) -> bool:
        """Validate the stored schema instead of interpreting the current entity schema."""
        return schema.schema_version in self.versions and DiscussionSchema.supports(
            schema.payload_schema,
            misplaced_namespace=self.name == "facebook" and schema.schema_version == "2",
        )

    def classify(self, record: StoredRecord, schema: SchemaContext) -> RecordKind:
        """Count replies as their observed kind; callers combine them with comments."""
        del schema
        kind = record.payload.get("kind")
        return kind if kind in ("post", "comment", "reply") else "record"
