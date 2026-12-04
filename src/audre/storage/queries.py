"""Query published records with stateless stable membership and complete ancestor context."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from audre.domain.contracts import JsonObject, StoredRecord
from audre.domain.browse import BrowseRequest
from audre.storage.browse_threads import BrowseThreads
from audre.storage.chronology import Chronology
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.queries import MatchObservation, QueryRecord, RecordPage, RecordQuery
from audre.domain.target_views import TargetInfo
from audre.storage.cursors import Cursor, CursorCodec
from audre.storage.database import Database
from audre.storage.observation_scope import ObservationScope
from audre.storage.tables import PublicationRow, RecordObservationRow, RecordRow
from audre.storage.materialization import RecordMaterializer
from audre.storage.target_queries import TargetQueries


class RecordQueries:
    """Provide local reads and an explicit entity-scope boundary for later authorization."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    def query(
        self,
        request: RecordQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> RecordPage:
        """Return matches plus full current ancestors without storing client read progress."""
        requested_entities = set(request.entities) | {target.entity for target in request.targets}
        if request.thread is not None:
            requested_entities.add(request.thread.entity)
        scope = ObservationScope(self.database, allowed_entities, principal)
        scope.require(requested_entities)
        with self.database.read() as session:
            cursor = scope.boundary(
                session,
                request,
                "records",
                request.cursor,
                controls={"cursor", "page_size", "max_response_records", "max_response_bytes"},
            )
            if request.after_publication > cursor.horizon:
                raise ConfigurationError(
                    "after_publication exceeds this database's publication boundary"
                )
            statement = self._matches(request, cursor.horizon, allowed_entities)
            if request.targets:
                statement = statement.where(
                    or_(
                        *(
                            and_(
                                RecordRow.entity == target.entity,
                                RecordRow.target == target.target,
                            )
                            for target in scope.targets(session, request.targets)
                        )
                    )
                )
            unavailable_root = None
            if request.thread is not None:
                thread = request.thread
                target = (
                    TargetQueries.resolve(session, thread.entity, thread.target)
                    if thread.target is not None
                    else None
                )
                selection = BrowseThreads.resolve(
                    session,
                    BrowseRequest(
                        entity=thread.entity,
                        target=target,
                        view="thread",
                        thread_id=thread.record_id,
                    ),
                    request.max_response_records,
                )
                unavailable_root = selection.unavailable_root
                statement = statement.where(RecordRow.id.in_(select(selection.members.c.id)))
            total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
            page = statement
            if request.order == "id":
                page = page.where(RecordRow.id > cursor.last).order_by(RecordRow.id)
            else:
                timestamp = self.timestamp(request)
                descending = request.order == "desc"
                if request.cursor is not None:
                    try:
                        position = (
                            datetime.fromisoformat(cursor.position)
                            if cursor.position is not None
                            else None
                        )
                    except ValueError as exc:
                        raise ConfigurationError("Invalid chronological cursor") from exc
                    if position is not None and position.tzinfo is None:
                        raise ConfigurationError("Invalid chronological cursor")
                    page = page.where(
                        Chronology.after(
                            timestamp,
                            RecordRow.id.__clause_element__(),
                            position,
                            cursor.last,
                            descending,
                        )
                    )
                page = page.order_by(
                    timestamp.is_(None),
                    timestamp.desc() if descending else timestamp.asc(),
                    RecordRow.id.desc() if descending else RecordRow.id.asc(),
                )
            matches = list(session.execute(page.limit(request.page_size + 1)))
            has_more = len(matches) > request.page_size
            matches = matches[: request.page_size]
            observations = {row.id: self._observation(observation) for row, observation in matches}
            rows = {row.id: row for row, _ in matches}
            if request.mode == "new_in_context":
                self.ancestors(session, rows, request.max_response_records, allowed_entities)
            if len(rows) > request.max_response_records:
                raise AudreError(
                    "Response exceeds record limit; reduce page_size or increase max_response_records"
                )
            ordered = (
                [row for row, _ in matches]
                if request.order != "id" and request.mode == "new_only"
                else self.ordered(rows)
            )
            values = [
                QueryRecord(
                    record=self.record(session, row),
                    is_match=row.id in observations,
                    matched_observation=observations.get(row.id),
                )
                for row in ordered
            ]
            schemas = self.schemas(session, ordered)
            following = (
                CursorCodec.encode(
                    Cursor(
                        kind="records",
                        fingerprint=cursor.fingerprint,
                        horizon=cursor.horizon,
                        last=matches[-1][0].id,
                        position=self.position(matches[-1][1], request),
                    )
                )
                if has_more
                else None
            )
            result = RecordPage(
                records=values,
                thread_root_unavailable=unavailable_root,
                schemas=schemas,
                target_metadata=self.targets(session, ordered),
                total_matches=total,
                snapshot_publication=cursor.horizon,
                next_cursor=following,
                next_after_publication=(
                    None if has_more or request.thread is not None else cursor.horizon
                ),
            )
            return scope.bounded(result, request.max_response_bytes)

    @staticmethod
    def timestamp(request: RecordQuery) -> ColumnElement[datetime | None] | ColumnElement[datetime]:
        """Select historical observation timestamps so pagination survives recollection."""
        return {
            "source_posted": RecordObservationRow.source_posted_at,
            "first_published": RecordObservationRow.first_published_at,
            "content_changed": RecordObservationRow.content_changed_at,
        }[request.time_field].__clause_element__()

    @staticmethod
    def position(observation: RecordObservationRow, request: RecordQuery) -> str | None:
        """Retain the selected observed timestamp as the keyset tie-break boundary."""
        value = {
            "source_posted": observation.source_posted_at,
            "first_published": observation.first_published_at,
            "content_changed": observation.content_changed_at,
        }[request.time_field]
        return value.isoformat() if request.order != "id" and value is not None else None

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
        timestamp = self.timestamp(request)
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

    def ancestors(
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
                parent = rows.get(current.parent_id) or session.scalar(
                    select(RecordRow).where(
                        RecordRow.id == current.parent_id,
                        RecordRow.entity == match.entity,
                        RecordRow.target == match.target,
                    )
                )
                if parent is None or parent.entity != match.entity or parent.target != match.target:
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
    def ordered(rows: dict[int, RecordRow]) -> list[RecordRow]:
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
    def record(session: Session, row: RecordRow) -> StoredRecord:
        """Return all stored payload values and current shared metadata."""
        publication = session.get(PublicationRow, row.last_publication_id)
        if publication is None:
            raise AudreError("Record publication provenance is missing")
        return RecordMaterializer.record(row, publication)

    @staticmethod
    def targets(session: Session, rows: list[RecordRow]) -> list[TargetInfo]:
        """Read current metadata once for each returned entity/target, including context."""
        grouped: dict[str, set[str]] = defaultdict(set)
        for row in rows:
            grouped[row.entity].add(row.target)
        return [
            info
            for entity, targets in sorted(grouped.items())
            for info in TargetQueries.details(session, entity, sorted(targets))
        ]

    @staticmethod
    def schemas(session: Session, rows: list[RecordRow]) -> list[JsonObject]:
        """Include each relevant schema snapshot exactly once, even across ancestors."""
        return RecordMaterializer.schemas(session, rows)
