"""Query published records with stateless stable membership and complete ancestor context."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, and_, exists, func, select
from sqlalchemy.orm import Session, aliased

from audre.domain.contracts import AttemptId, JsonObject, RunId, StoredRecord
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.queries import MatchObservation, QueryRecord, RecordPage, RecordQuery
from audre.storage.cursors import Cursor, CursorCodec
from audre.storage.database import Database
from audre.storage.tables import EntitySchemaRow, PublicationRow, RecordObservationRow, RecordRow


class RecordQueries:
    """Provide local reads and an explicit entity-scope boundary for later authorization."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def query(
        self, request: RecordQuery, *, allowed_entities: frozenset[str] | None = None
    ) -> RecordPage:
        """Return matches plus full current ancestors without storing client read progress."""
        filters = request.model_dump(
            mode="json",
            exclude={"cursor", "page_size", "max_response_records", "max_response_bytes"},
        )
        filters["database"] = self.database.cursor_identity()
        fingerprint = CursorCodec.fingerprint(filters, allowed_entities)
        with self.database.read() as session:
            maximum = session.scalar(select(func.max(PublicationRow.id))) or 0
            cursor = (
                CursorCodec.decode(request.cursor, "records", fingerprint, maximum)
                if request.cursor
                else Cursor(kind="records", fingerprint=fingerprint, horizon=maximum, last=0)
            )
            if request.after_publication > cursor.horizon:
                raise ConfigurationError(
                    "after_publication exceeds this database's publication boundary"
                )
            statement = self._matches(request, cursor.horizon, allowed_entities)
            total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
            matches = list(
                session.execute(
                    statement.where(RecordRow.id > cursor.last)
                    .order_by(RecordRow.id)
                    .limit(request.page_size + 1)
                )
            )
            has_more = len(matches) > request.page_size
            matches = matches[: request.page_size]
            observations = {row.id: self._observation(observation) for row, observation in matches}
            rows = {row.id: row for row, observation in matches}
            if request.mode == "new_in_context":
                self._ancestors(session, rows, request.max_response_records, allowed_entities)
            if len(rows) > request.max_response_records:
                raise AudreError(
                    "Response exceeds record limit; reduce page_size or increase max_response_records"
                )
            ordered = self._ordered(rows)
            values = [
                QueryRecord(
                    record=self._record(session, row),
                    is_match=row.id in observations,
                    matched_observation=observations.get(row.id),
                )
                for row in ordered
            ]
            schemas = self._schemas(session, ordered)
            following = (
                CursorCodec.encode(
                    Cursor(
                        kind="records",
                        fingerprint=fingerprint,
                        horizon=cursor.horizon,
                        last=matches[-1][0].id,
                    )
                )
                if has_more
                else None
            )
            result = RecordPage(
                records=values,
                schemas=schemas,
                total_matches=total,
                snapshot_publication=cursor.horizon,
                next_cursor=following,
                next_after_publication=None if has_more else cursor.horizon,
            )
            if len(result.model_dump_json().encode()) > request.max_response_bytes:
                raise AudreError(
                    "Complete response exceeds byte limit; reduce page_size or increase max_response_bytes"
                )
            return result

    def _matches(
        self, request: RecordQuery, horizon: int, allowed: frozenset[str] | None
    ) -> Select[RecordRow, RecordObservationRow]:
        """Select membership using observation metadata frozen at the publication horizon."""
        latest = (
            select(
                RecordObservationRow.record_id,
                func.max(RecordObservationRow.publication_id).label("publication_id"),
            )
            .where(RecordObservationRow.publication_id <= horizon)
            .group_by(RecordObservationRow.record_id)
            .subquery()
        )
        statement = (
            select(RecordRow, RecordObservationRow)
            .join(latest, latest.c.record_id == RecordRow.id)
            .join(
                RecordObservationRow,
                and_(
                    RecordObservationRow.record_id == latest.c.record_id,
                    RecordObservationRow.publication_id == latest.c.publication_id,
                ),
            )
        )
        if allowed is not None:
            statement = statement.where(RecordRow.entity.in_(allowed))
        if request.entities:
            statement = statement.where(RecordRow.entity.in_(request.entities))
        if request.record_ids:
            statement = statement.where(RecordRow.id.in_(request.record_ids))
        timestamp = {
            "source_posted": RecordObservationRow.source_posted_at,
            "first_published": RecordObservationRow.first_published_at,
            "content_changed": RecordObservationRow.content_changed_at,
        }[request.time_field]
        if request.since is not None:
            statement = statement.where(timestamp >= request.since)
        if request.until is not None:
            statement = statement.where(timestamp < request.until)
        observation = aliased(RecordObservationRow)
        incremental = select(observation.record_id).where(
            observation.record_id == RecordRow.id,
            observation.publication_id > request.after_publication,
            observation.publication_id <= horizon,
        )
        if request.time_field == "first_published":
            incremental = incremental.where(observation.first_seen.is_(True))
        elif request.time_field == "content_changed":
            incremental = incremental.where(observation.content_changed.is_(True))
        statement = statement.where(exists(incremental))
        if request.profile is not None or request.plan is not None or request.run_id is not None:
            provenance = (
                select(observation.record_id)
                .join(PublicationRow, PublicationRow.id == observation.publication_id)
                .where(observation.record_id == RecordRow.id, observation.publication_id <= horizon)
            )
            for column, value in (
                (PublicationRow.profile, request.profile),
                (PublicationRow.plan, request.plan),
                (PublicationRow.run_id, str(request.run_id) if request.run_id else None),
            ):
                if value is not None:
                    provenance = provenance.where(column == value)
            statement = statement.where(exists(provenance))
        return statement

    def _ancestors(
        self,
        session: Session,
        rows: dict[int, RecordRow],
        limit: int,
        allowed: frozenset[str] | None,
    ) -> None:
        """Follow each same-entity chain completely, deduplicating shared ancestors."""
        for match in list(rows.values()):
            current = match
            visited = {match.id}
            while current.parent_id is not None:
                if current.parent_id in visited:
                    raise AudreError("Corrupt record ancestry: cycle")
                visited.add(current.parent_id)
                parent = rows.get(current.parent_id) or session.get(RecordRow, current.parent_id)
                if parent is None or parent.entity != match.entity:
                    raise AudreError("Corrupt record ancestry: missing or cross-entity parent")
                if allowed is not None and parent.entity not in allowed:
                    raise AudreError("Ancestor access denied")
                rows[parent.id] = parent
                if len(rows) > limit:
                    raise AudreError(
                        "Complete ancestor chains exceed record limit; increase max_response_records"
                    )
                current = parent

    @staticmethod
    def _ordered(rows: dict[int, RecordRow]) -> list[RecordRow]:
        """Emit parents first and siblings by source time, unknown dates last, then ID."""
        children: dict[int | None, list[RecordRow]] = defaultdict(list)
        for row in rows.values():
            children[row.parent_id if row.parent_id in rows else None].append(row)
        for values in children.values():
            values.sort(
                key=lambda row: (
                    row.source_posted_at is None,
                    row.source_posted_at or datetime.max.replace(tzinfo=UTC),
                    row.id,
                )
            )
        pending = list(reversed(children[None]))
        ordered: list[RecordRow] = []
        while pending:
            row = pending.pop()
            ordered.append(row)
            pending.extend(reversed(children[row.id]))
        if len(ordered) != len(rows):
            raise AudreError("Corrupt record ancestry")
        return ordered

    @staticmethod
    def _observation(row: RecordObservationRow) -> MatchObservation:
        """Expose why a current record belongs to the fixed match set."""
        return MatchObservation(
            publication_id=row.publication_id,
            source_posted_at=row.source_posted_at,
            first_published_at=row.first_published_at,
            content_changed_at=row.content_changed_at,
        )

    @staticmethod
    def _record(session: Session, row: RecordRow) -> StoredRecord:
        """Return all stored payload values and current shared metadata."""
        publication = session.get(PublicationRow, row.last_publication_id)
        if publication is None:
            raise AudreError("Record publication provenance is missing")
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

    @staticmethod
    def _schemas(session: Session, rows: list[RecordRow]) -> list[JsonObject]:
        """Include each relevant schema snapshot exactly once, even across ancestors."""
        definitions: list[JsonObject] = []
        for key in sorted({(row.entity, row.schema_version) for row in rows}):
            schema = session.get(EntitySchemaRow, key)
            if schema is None:
                raise AudreError("Record schema metadata is missing")
            definitions.append(schema.definition)
        return definitions
