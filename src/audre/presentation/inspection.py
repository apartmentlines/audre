"""Prepare explicit complete-record JSON and bounded HTML-safe inspection previews."""

from __future__ import annotations

from collections.abc import Iterator
from html import escape
import json

from audre.domain.browse import RecordDetail
from audre.domain.contracts import JsonObject
from audre.presentation.generic import ContentPreview, JsonPreview


class RecordInspection:
    """Exclude operational configuration while preserving every collected record field."""

    @staticmethod
    def values(detail: RecordDetail) -> JsonObject:
        """Expose published data/schema only, never database URLs or installation paths."""
        return {
            "record": detail.record.model_dump(mode="json"),
            "schema": detail.schema_context.model_dump(mode="json", exclude={"current_entity"}),
            "publication_watermark": detail.watermark,
        }

    @classmethod
    def chunks(cls, detail: RecordDetail) -> Iterator[str]:
        """Stream complete JSON in fixed output chunks without a whole-response string."""
        for part in json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False).iterencode(
            cls.values(detail)
        ):
            for offset in range(0, len(part), 16384):
                yield part[offset : offset + 16384]

    @classmethod
    def preview(cls, detail: RecordDetail, max_bytes: int) -> JsonPreview:
        """Budget escaped UTF-8 output, reserving room for navigation and other page markup."""
        budget = max(0, max_bytes - 16384)
        parts: list[str] = []
        for part in cls.chunks(detail):
            size = len(escape(part).encode())
            if size > budget:
                return ContentPreview.json(cls.values(detail)).model_copy(
                    update={"truncated": True}
                )
            budget -= size
            parts.append(part)
        return JsonPreview(text="".join(parts), truncated=False)
