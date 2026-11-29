"""Materialize shared record values with batched immutable schemas and provenance."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from audre.domain.contracts import AttemptId, JsonObject, RunId, StoredRecord
from audre.domain.errors import AudreError
from audre.storage.tables import EntitySchemaRow, PublicationRow, RecordRow


class RecordMaterializer:
    """Share metadata interpretation between MCP and local browsing."""

    @staticmethod
    def record(row: RecordRow, publication: PublicationRow) -> StoredRecord:
        """Detach one record using its permanent publication provenance."""
        return StoredRecord(
            id=row.id,
            entity=row.entity,
            source_identity=row.source_identity,
            source_parent_identity=row.source_parent_identity,
            source_root_identity=row.source_root_identity,
            parent_unavailable_reason=row.parent_unavailable_reason,
            parent_verified_at=row.parent_verified_at,
            parent_id=row.parent_id,
            target=row.target,
            source_url=row.source_url,
            source_posted_at=row.source_posted_at,
            source_modified_at=row.source_modified_at,
            retrieved_at=row.retrieved_at,
            first_published_at=row.first_published_at,
            content_changed_at=row.content_changed_at,
            schema_version=row.schema_version,
            payload=row.payload,
            run_id=RunId(value=UUID(publication.run_id)),
            attempt_id=AttemptId(value=UUID(publication.attempt_id)),
            profile=publication.profile,
            plan=publication.plan,
        )

    @classmethod
    def records(cls, session: Session, rows: Sequence[RecordRow]) -> list[StoredRecord]:
        """Load provenance in one batch instead of a query for each card."""
        if not rows:
            return []
        publications = {
            value.id: value
            for value in session.scalars(
                select(PublicationRow).where(
                    PublicationRow.id.in_({row.last_publication_id for row in rows})
                )
            )
        }
        if any(row.last_publication_id not in publications for row in rows):
            raise AudreError("Record publication provenance is missing")
        return [cls.record(row, publications[row.last_publication_id]) for row in rows]

    @staticmethod
    def schemas(session: Session, rows: Sequence[RecordRow]) -> list[JsonObject]:
        """Read each immutable schema once with a bounded composite-key query."""
        keys = sorted({(row.entity, row.schema_version) for row in rows})
        if not keys:
            return []
        definitions = {
            (value.entity, value.version): value.definition
            for value in session.scalars(
                select(EntitySchemaRow).where(
                    tuple_(EntitySchemaRow.entity, EntitySchemaRow.version).in_(keys)
                )
            )
        }
        if set(definitions) != set(keys):
            raise AudreError("Record schema metadata is missing")
        return [definitions[key] for key in keys]
