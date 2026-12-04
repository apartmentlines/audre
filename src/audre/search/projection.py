"""Project complete current payloads and metadata into versioned search documents."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from pydantic import JsonValue

from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.domain.contracts import JsonObject
from audre.storage.tables import RecordRow, TargetRow


class SearchProjection:
    """Keep identity stable and make every searchable change detectable during reconciliation."""

    VERSION: int = 1
    SETTINGS: dict[str, list[str]] = {
        "searchableAttributes": ["title", "text", "target_name", "target_description"],
        "filterableAttributes": [
            "entity",
            "target",
            "kind",
            "source_posted",
            "first_published",
            "content_changed",
        ],
        "displayedAttributes": ["id", "entity", "fingerprint"],
    }

    @staticmethod
    def encode(value: object) -> bytes:
        """Measure exactly the UTF-8 JSON bytes submitted through the SDK's bytes API."""
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()

    @classmethod
    def text_values(cls, value: JsonValue) -> Iterator[str]:
        """Extract complete human-readable scalar content without exposing JSON syntax in excerpts."""
        if isinstance(value, dict):
            for item in value.values():
                yield from cls.text_values(item)
        elif isinstance(value, list):
            for item in value:
                yield from cls.text_values(item)
        elif value is not None:
            yield str(value)

    @classmethod
    def excerpt(cls, payload: JsonObject, query: str) -> str:
        """Prefer the matched content field, then other scalar values for generic records."""
        values = [
            *cls.text_values(payload.get("content")),
            *cls.text_values({key: value for key, value in payload.items() if key != "content"}),
        ]
        text = next(
            (value for value in values if query.casefold() in value.casefold()), "\n".join(values)
        )
        position = text.casefold().find(query.casefold()) if query else 0
        start = max(0, position - 100)
        return (
            ("…" if start else "")
            + text[start : start + 500]
            + ("…" if len(text) > start + 500 else "")
        )

    @classmethod
    def document(cls, row: RecordRow, target: TargetRow | None = None) -> JsonObject:
        """Index the entire payload, independent of presentation preview or schema binding."""
        content = row.payload.get("content")
        title = content.get("title") if isinstance(content, dict) else row.payload.get("title")
        kind = row.payload.get("kind")
        document: JsonObject = {
            "id": str(row.id),
            "entity": row.entity,
            "target": row.target,
            "kind": (
                kind if isinstance(kind, str) and kind in {"post", "comment", "reply"} else "record"
            ),
            "title": title if isinstance(title, str) else "",
            "text": cls.encode(row.payload).decode(),
            "target_name": target.name if target else None,
            "target_description": target.description if target else None,
            "source_identity": row.source_identity,
            "source_url": row.source_url,
            "parent_id": row.parent_id,
            "source_parent_identity": row.source_parent_identity,
            "source_root_identity": row.source_root_identity,
            "parent_unavailable_reason": row.parent_unavailable_reason,
            "schema_version": row.schema_version,
            "projection_version": cls.VERSION,
            "source_posted": row.source_posted_at.timestamp() if row.source_posted_at else None,
            "first_published": row.first_published_at.timestamp(),
            "content_changed": row.content_changed_at.timestamp(),
        }
        document["fingerprint"] = hashlib.sha256(cls.encode(document)).hexdigest()
        return document

    @staticmethod
    def targets(session: Session, rows: Iterable[RecordRow]) -> dict[tuple[str, str], TargetRow]:
        """Read target descriptions once for a bounded record batch."""
        entities = {row.entity for row in rows}
        return {
            (target.entity, target.canonical_target): target
            for target in session.scalars(select(TargetRow).where(TargetRow.entity.in_(entities)))
        }
