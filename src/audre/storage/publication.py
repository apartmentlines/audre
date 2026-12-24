"""Publish complete execution results atomically after obtaining exclusive ownership."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from time import monotonic
from threading import Event as Cancellation

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.config.entities import IdentityResolver, PayloadValidator
from audre.diagnostics.logging import EventLogging
from audre.domain.contracts import (
    AttemptId,
    CollectedRecord,
    Contract,
    Entity,
    Event,
    JsonObject,
    Name,
    RunId,
    TargetResolution,
)
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.retrieval import CollectionCompletion, TargetCollection
from audre.storage.catalog import EntityCatalog
from audre.storage.database import Database
from audre.storage.locks import Ownership
from audre.storage.tracking import CollectionTracking
from audre.storage.targets import TargetPublisher
from audre.search.state import SearchState
from audre.storage.tables import (
    PublicationRow,
    RecordObservationRow,
    RecordRow,
    RevisionRow,
    TargetResolutionRow,
)


class PublicationContext(Contract):
    """Permanent execution provenance, independent of audit retention."""

    run_id: RunId
    attempt_id: AttemptId
    profile: Name
    plan: Name
    parent_attempt_id: AttemptId | None = None
    target: str | None = None


class PublicationResult(Contract):
    """Summarize changes made by one independently committed execution."""

    publication_id: int
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    record_ids: list[int] = Field(default_factory=list)


class Publisher:
    """Reconcile temporary records against current committed values under ownership."""

    metadata_fields: tuple[str, ...] = (
        "source_url",
        "source_posted_at",
        "source_modified_at",
        "source_parent_identity",
        "source_root_identity",
        "parent_unavailable_reason",
        "parent_verified_at",
    )

    def __init__(self, database: Database, identities: IdentityResolver | None = None) -> None:
        self.database: Database = database
        self.ownership: Ownership = Ownership(database)
        self.identities: IdentityResolver = identities or IdentityResolver()

    def committed(self, attempt_id: AttemptId) -> PublicationResult | None:
        """Recover the committed receipt when subsequent diagnostic work raises an error."""
        with self.database.read() as session:
            row = session.scalar(
                select(PublicationRow).where(PublicationRow.attempt_id == str(attempt_id.value))
            )
            if row is None:
                return None
            return PublicationResult(
                publication_id=row.id,
                inserted=row.inserted,
                updated=row.updated,
                unchanged=row.unchanged,
                skipped=row.skipped,
                record_ids=list(
                    session.scalars(
                        select(RecordObservationRow.record_id)
                        .where(RecordObservationRow.publication_id == row.id)
                        .order_by(RecordObservationRow.record_id)
                    )
                ),
            )

    def publish(
        self,
        records: Sequence[CollectedRecord],
        entities: Mapping[str, Entity],
        context: PublicationContext,
        now: datetime,
        *,
        cancellation: Cancellation | None = None,
        lock_timeout: float = 30,
        targets: Sequence[TargetResolution] = (),
        collections: Sequence[CollectionCompletion] = (),
    ) -> PublicationResult:
        """Atomically publish records, versions, identities and observation provenance.

        :raises AudreError: For cancellation, invalid hierarchy or an identity collision.
        :raises ConfigurationError: For undeclared entities or invalid payload/schema metadata.
        """
        observed = [record.model_copy(deep=True) for record in records]
        definitions = {name: entity.model_copy(deep=True) for name, entity in entities.items()}
        completions = [
            CollectionCompletion.model_validate(item.model_dump()) for item in collections
        ]
        if context.target is not None:
            if definitions and not completions:
                raise ConfigurationError(
                    "Target publication requires collection and metadata evidence"
                )
            if any(item.requested_target != context.target for item in completions):
                raise ConfigurationError("Publication completion exceeds target execution scope")
            permitted = {(item.scope.entity, item.scope.target) for item in completions}
            if any((record.entity, record.target) not in permitted for record in observed):
                raise ConfigurationError("Publication records lack target completion evidence")
            if any(
                item.requested != context.target or (item.entity, item.resolved) not in permitted
                for item in targets
            ):
                raise ConfigurationError("Publication alias exceeds target execution scope")
        if any(name != entity.name for name, entity in definitions.items()):
            raise ConfigurationError("Entity mapping keys must match their declared names")
        if any(record.entity not in definitions for record in observed):
            raise ConfigurationError("Collected record refers to an undeclared entity")
        collection_scopes: set[tuple[str, str]] = set()
        for completion in completions:
            scope = completion.scope
            key = scope.entity, scope.target
            if scope.entity not in definitions:
                raise ConfigurationError("Collection completion refers to an undeclared entity")
            if key in collection_scopes:
                raise ConfigurationError("Duplicate target completion in one publication")
            collection_scopes.add(key)
            TargetCollection(
                records=[record for record in observed if (record.entity, record.target) == key],
                completion=completion,
            )
        seen: set[tuple[str, str]] = set()
        for record in observed:
            key = (record.entity, record.source_identity)
            if key in seen:
                raise AudreError("One attempt collected the same entity identity more than once")
            seen.add(key)
        started = monotonic()
        self.event(
            context,
            definitions,
            "publication.started",
            "Publishing validated execution observations",
            {"records": len(observed), "lock_timeout_seconds": lock_timeout},
        )
        with self.ownership.publication(sorted(definitions), lock_timeout, cancellation):
            with self.database.transaction() as session:
                self._check_cancelled(cancellation)
                for entity in definitions.values():
                    EntityCatalog().ensure_schema(session, entity)
                publication = PublicationRow(
                    run_id=str(context.run_id.value),
                    attempt_id=str(context.attempt_id.value),
                    profile=context.profile,
                    plan=context.plan,
                    parent_attempt_id=(
                        str(context.parent_attempt_id.value) if context.parent_attempt_id else None
                    ),
                    target=context.target,
                    published_at=now,
                )
                session.add(publication)
                session.flush()
                result = PublicationResult(publication_id=publication.id)
                for record in observed:
                    self._check_cancelled(cancellation)
                    self.reconcile(session, record, definitions[record.entity], result, now)
                self._resolve_available_parents(session, definitions, result, now)
                resolutions = [
                    TargetResolution(
                        entity=item.scope.entity,
                        requested=item.requested_target,
                        resolved=item.scope.target,
                    )
                    for item in completions
                ]
                self.publish_targets(
                    session,
                    [*targets, *resolutions],
                    observed,
                    result.publication_id,
                    collection_scopes,
                )
                TargetPublisher.reconcile(session, completions, result.publication_id)
                CollectionTracking(self.database).reconcile(
                    session, completions, result.publication_id
                )
                publication.inserted = result.inserted
                publication.updated = result.updated
                publication.unchanged = result.unchanged
                publication.skipped = result.skipped
                SearchState.publication(session, result.publication_id)
                self._check_cancelled(cancellation)
        self.event(
            context,
            definitions,
            "publication.completed",
            "Execution publication committed",
            {
                "publication_id": result.publication_id,
                "inserted": result.inserted,
                "updated": result.updated,
                "unchanged": result.unchanged,
                "skipped": result.skipped,
                "duration_seconds": monotonic() - started,
            },
        )
        return result

    @staticmethod
    def event(
        context: PublicationContext,
        entities: Mapping[str, Entity],
        operation: str,
        message: str,
        details: JsonObject,
    ) -> None:
        """Emit outside the publication transaction so diagnostics cannot nest a writer."""
        EventLogging.event(
            Event(
                occurred_at=datetime.now(UTC),
                severity="info",
                operation=operation,
                message=message,
                run_id=context.run_id,
                attempt_id=context.attempt_id,
                profile=context.profile,
                plan=context.plan,
                entities=list(entities),
                details=details,
            )
        )

    def publish_targets(
        self,
        session: Session,
        targets: Sequence[TargetResolution],
        records: Sequence[CollectedRecord],
        publication_id: int,
        verified_targets: set[tuple[str, str]],
    ) -> None:
        """Publish only aliases supported by this batch, atomically with their records."""
        observed = {(record.entity, record.target) for record in records} | verified_targets
        seen: dict[tuple[str, str], str] = {}
        for target in targets:
            if (target.entity, target.resolved) not in observed:
                raise ConfigurationError("Target resolution has no supporting collected records")
            key = (target.entity, self.digest(target.requested))
            if key in seen and seen[key] != target.resolved:
                raise ConfigurationError("Conflicting target resolutions in one publication")
            seen[key] = target.resolved
            row = session.get(TargetResolutionRow, key)
            if row is not None and row.requested != target.requested:
                raise AudreError("Target identity digest collision; publication refused")
            if row is None:
                row = TargetResolutionRow(
                    entity=target.entity, requested_digest=key[1], requested=target.requested
                )
                session.add(row)
            row.resolved = target.resolved
            row.publication_id = publication_id

    @staticmethod
    def _check_cancelled(cancellation: Cancellation | None) -> None:
        """Cancellation never turns a partially staged publication into a commit."""
        if cancellation is not None and cancellation.is_set():
            raise AudreError("Publication cancelled", ErrorCategory.CANCELLATION)

    @staticmethod
    def digest(identity: str) -> str:
        """Produce a portable bounded index key while retaining full identity text."""
        return hashlib.sha256(identity.encode()).hexdigest()

    def _find(self, session: Session, entity: str, identity: str) -> RecordRow | None:
        """Read current values and reject any digest collision rather than merging identities."""
        row = session.scalar(
            select(RecordRow).where(
                RecordRow.entity == entity, RecordRow.identity_digest == self.digest(identity)
            )
        )
        if row is not None and row.source_identity != identity:
            raise AudreError("Source identity digest collision; publication refused")
        return row

    def reconcile(
        self,
        session: Session,
        record: CollectedRecord,
        entity: Entity,
        result: PublicationResult,
        now: datetime,
    ) -> None:
        """Merge one observation only after exclusive ownership has been acquired."""
        if record.schema_version != entity.schema_version:
            raise ConfigurationError(
                f"Entity {entity.name}: collected schema_version differs from definition"
            )
        existing = self._find(session, entity.name, record.source_identity)
        inserted_before, updated_before = result.inserted, result.updated
        if existing is not None and entity.tracking_policy == "skip":
            result.skipped += 1
            stored = existing
        else:
            validator = PayloadValidator(entity)
            payload = (
                validator.create(record.payload)
                if existing is None
                else validator.update(existing.payload, record.payload)
            )
            if self.identities.resolve(entity, payload, record.target) != record.source_identity:
                raise AudreError("Collected identity does not match entity metadata")
            parent_identity = (
                record.source_parent_identity
                if existing is None or "source_parent_identity" in record.model_fields_set
                else existing.source_parent_identity
            )
            relationship = {
                field: (
                    getattr(record, field)
                    if existing is None or field in record.model_fields_set
                    else getattr(existing, field)
                )
                for field in (
                    "source_root_identity",
                    "parent_unavailable_reason",
                    "parent_verified_at",
                )
            }
            record = CollectedRecord.model_validate(
                record.model_dump(exclude_unset=True)
                | relationship
                | {"source_parent_identity": parent_identity}
            )
            parent = self._parent(
                session,
                entity.name,
                parent_identity,
                existing,
                target=record.target,
                allow_unavailable=record.parent_unavailable_reason is not None,
                root_identity=record.source_root_identity,
            )
            if parent is not None:
                record = record.model_copy(
                    update={"parent_unavailable_reason": None, "parent_verified_at": None}
                )
            if existing is None:
                stored = self._insert(session, record, payload, parent, result.publication_id, now)
                result.inserted += 1
            else:
                stored = existing
                self._update(session, stored, record, payload, parent, entity, result, now)
        session.flush()
        session.add(
            RecordObservationRow(
                record_id=stored.id,
                publication_id=result.publication_id,
                source_posted_at=stored.source_posted_at,
                first_published_at=stored.first_published_at,
                content_changed_at=stored.content_changed_at,
                first_seen=result.inserted > inserted_before,
                content_changed=result.inserted > inserted_before
                or result.updated > updated_before,
            )
        )
        result.record_ids.append(stored.id)

    def _parent(
        self,
        session: Session,
        entity: str,
        identity: str | None,
        existing: RecordRow | None,
        *,
        target: str,
        allow_unavailable: bool = False,
        root_identity: str | None = None,
    ) -> RecordRow | None:
        """Require a published or earlier-in-attempt parent and reject ancestor cycles."""
        if identity is None:
            return None
        parent = self._find(session, entity, identity)
        if parent is None:
            if allow_unavailable:
                return None
            raise AudreError("Parent must be in this entity and published or collected earlier")
        if parent.target != target:
            raise AudreError("Record parent belongs to a different target")
        visited = {existing.id} if existing is not None else set()
        current: RecordRow | None = parent
        while current is not None:
            if current.id in visited:
                raise AudreError("Record parent cycle or self-link")
            visited.add(current.id)
            if root_identity is not None:
                if (
                    current.source_parent_identity is None
                    and current.source_identity != root_identity
                ):
                    raise AudreError("Record root contradicts its ancestor chain")
                if (
                    current.source_root_identity is not None
                    and current.source_root_identity != root_identity
                ):
                    raise AudreError("Record root contradicts its parent root")
            current = (
                session.get(RecordRow, current.parent_id) if current.parent_id is not None else None
            )
            if current is not None and current.entity != entity:
                raise AudreError("Cross-entity record parent")
        return parent

    def _resolve_available_parents(
        self,
        session: Session,
        entities: Mapping[str, Entity],
        result: PublicationResult,
        now: datetime,
    ) -> None:
        """Link confirmed unavailable ancestors when they arrive, within this publication."""
        pending = list(
            session.scalars(
                select(RecordRow).where(
                    RecordRow.entity.in_(entities),
                    RecordRow.parent_id.is_(None),
                    RecordRow.source_parent_identity.is_not(None),
                    RecordRow.parent_unavailable_reason.is_not(None),
                )
            )
        )
        for row in pending:
            parent = self._parent(
                session,
                row.entity,
                row.source_parent_identity,
                row,
                target=row.target,
                allow_unavailable=True,
                root_identity=row.source_root_identity,
            )
            if parent is None:
                continue
            observed = CollectedRecord(
                entity=row.entity,
                source_identity=row.source_identity,
                source_parent_identity=row.source_parent_identity,
                source_root_identity=row.source_root_identity,
                parent_unavailable_reason=None,
                parent_verified_at=None,
                target=row.target,
                retrieved_at=row.retrieved_at,
                schema_version=row.schema_version,
                payload=row.payload,
            )
            self._update(
                session, row, observed, row.payload, parent, entities[row.entity], result, now
            )
            if row.first_publication_id == result.publication_id:
                result.updated -= 1
            observation = session.get(RecordObservationRow, (row.id, result.publication_id))
            if observation is None:
                session.add(
                    RecordObservationRow(
                        record_id=row.id,
                        publication_id=result.publication_id,
                        source_posted_at=row.source_posted_at,
                        first_published_at=row.first_published_at,
                        content_changed_at=row.content_changed_at,
                        first_seen=False,
                        content_changed=True,
                    )
                )
                result.record_ids.append(row.id)
            else:
                observation.content_changed = True
                observation.content_changed_at = row.content_changed_at
            session.flush()

    def _insert(
        self,
        session: Session,
        record: CollectedRecord,
        payload: JsonObject,
        parent: RecordRow | None,
        publication_id: int,
        now: datetime,
    ) -> RecordRow:
        """Insert a new record after its parent and preserve unknown source dates."""
        row = RecordRow(
            entity=record.entity,
            source_identity=record.source_identity,
            identity_digest=self.digest(record.source_identity),
            parent_id=parent.id if parent else None,
            source_parent_identity=record.source_parent_identity,
            source_root_identity=record.source_root_identity,
            parent_unavailable_reason=record.parent_unavailable_reason,
            parent_verified_at=record.parent_verified_at,
            target=record.target,
            source_url=record.source_url,
            source_posted_at=record.source_posted_at,
            source_modified_at=record.source_modified_at,
            retrieved_at=record.retrieved_at,
            first_published_at=now,
            content_changed_at=now,
            schema_version=record.schema_version,
            payload=payload,
            first_publication_id=publication_id,
            last_publication_id=publication_id,
        )
        session.add(row)
        session.flush()
        return row

    def _update(
        self,
        session: Session,
        stored: RecordRow,
        observed: CollectedRecord,
        payload: JsonObject,
        parent: RecordRow | None,
        entity: Entity,
        result: PublicationResult,
        now: datetime,
    ) -> None:
        """Version actual content/metadata changes, never retrieval-only observations."""
        before = self._snapshot(stored)
        changes = {
            field: getattr(observed, field)
            for field in self.metadata_fields
            if field in observed.model_fields_set
        }
        changed = (
            stored.payload != payload
            or stored.parent_id != (parent.id if parent else None)
            or stored.target != observed.target
            or stored.schema_version != observed.schema_version
            or any(getattr(stored, field) != value for field, value in changes.items())
        )
        if changed:
            if entity.tracking_policy == "version":
                session.add(
                    RevisionRow(
                        record_id=stored.id,
                        entity=stored.entity,
                        schema_version=stored.schema_version,
                        snapshot=before,
                        replaced_at=now,
                        publication_id=result.publication_id,
                    )
                )
            stored.payload = payload
            stored.parent_id = parent.id if parent else None
            stored.target = observed.target
            stored.schema_version = observed.schema_version
            for field, value in changes.items():
                setattr(stored, field, value)
            stored.content_changed_at = now
            result.updated += 1
        else:
            result.unchanged += 1
        stored.retrieved_at = observed.retrieved_at
        stored.last_publication_id = result.publication_id

    def _snapshot(self, row: RecordRow) -> JsonObject:
        """Preserve complete previous content and source metadata, excluding audit state."""
        return {
            "payload": row.payload,
            "parent_id": row.parent_id,
            "source_parent_identity": row.source_parent_identity,
            "source_root_identity": row.source_root_identity,
            "parent_unavailable_reason": row.parent_unavailable_reason,
            "parent_verified_at": (
                row.parent_verified_at.isoformat() if row.parent_verified_at else None
            ),
            "target": row.target,
            "source_url": row.source_url,
            "source_posted_at": row.source_posted_at.isoformat() if row.source_posted_at else None,
            "source_modified_at": (
                row.source_modified_at.isoformat() if row.source_modified_at else None
            ),
            "content_changed_at": row.content_changed_at.isoformat(),
        }
