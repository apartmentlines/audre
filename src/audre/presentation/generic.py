"""Provide bounded, explicitly labeled inspection of arbitrary collected JSON."""

from __future__ import annotations

import json

from pydantic import JsonValue

from audre.domain.contracts import Contract, StoredRecord
from audre.presentation.contracts import DisplayField, PresentedContent, SchemaContext


class JsonPreview(Contract):
    """A readable excerpt whose truncation can never be mistaken for complete data."""

    text: str
    truncated: bool


class ContentPreview:
    """Bound card text and JSON independently from full-record inspection."""

    BODY_CHARACTERS: int = 4000
    JSON_CHARACTERS: int = 4000
    FIELD_COUNT: int = 40

    @staticmethod
    def json(value: JsonValue, limit: int = JSON_CHARACTERS) -> JsonPreview:
        """Incrementally encode at most ``limit`` visible characters of any JSON value."""
        if limit < 1:
            raise ValueError("preview limit must be positive")
        parts: list[str] = []
        remaining = limit
        for part in json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False).iterencode(
            value
        ):
            if len(part) > remaining:
                parts.append(part[:remaining])
                return JsonPreview(text="".join(parts), truncated=True)
            parts.append(part)
            remaining -= len(part)
        return JsonPreview(text="".join(parts), truncated=False)

    @classmethod
    def fields(cls, value: JsonValue, descriptions: dict[str, str]) -> list[DisplayField]:
        """Retain small value types and mark large values as explicit JSON excerpts."""
        items = value.items() if isinstance(value, dict) else [("value", value)]
        result: list[DisplayField] = []
        remaining = cls.JSON_CHARACTERS
        for name, child in items:
            if len(result) == cls.FIELD_COUNT or remaining <= 0:
                break
            preview = (
                JsonPreview(text=child[:remaining], truncated=len(child) > remaining)
                if isinstance(child, str)
                else cls.json(child, remaining)
            )
            remaining -= len(preview.text)
            result.append(
                DisplayField(
                    name=name,
                    label=cls.text(descriptions.get(name, name), 200),
                    value=preview.text if preview.truncated else child,
                    truncated=preview.truncated,
                )
            )
        return result

    @staticmethod
    def field_count(value: JsonValue) -> int:
        """Count object fields while treating any other JSON value as one field."""
        return len(value) if isinstance(value, dict) else 1

    @staticmethod
    def text(value: str, limit: int = BODY_CHARACTERS) -> str:
        """Label text excerpts explicitly without pretending they are complete content."""
        suffix = "… [preview]"
        return (
            value if len(value) <= limit else value[: max(0, limit - len(suffix))] + suffix[:limit]
        )


class GenericAdapter:
    """Show schema-labeled values without guessing source-specific semantics."""

    name: str = "generic"

    def supports(self, schema: SchemaContext) -> bool:
        """All stored schema versions support generic inspection."""
        del schema
        return True

    def present(self, record: StoredRecord, schema: SchemaContext) -> PresentedContent:
        """Preserve absent/null/zero distinctions and point oversized data to full inspection."""
        fields = ContentPreview.fields(record.payload, schema.field_descriptions)
        field_count = ContentPreview.field_count(record.payload)
        notices = (
            ["Preview only; read the full record for complete data."]
            if len(fields) < field_count or any(field.truncated for field in fields)
            else []
        )
        return PresentedContent(extra_fields=fields, notices=notices)
