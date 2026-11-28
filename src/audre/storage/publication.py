"""Publish complete plan results atomically after obtaining exclusive ownership."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import datetime
from threading import Event as Cancellation

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.config.entities import IdentityResolver, PayloadValidator
from audre.domain.contracts import (
    AttemptId,
    CollectedRecord,
    Contract,
    Entity,
    JsonObject,
    Name,
    RunId,
    TargetResolution,
)
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.storage.catalog import EntityCatalog
from audre.storage.database import Database
from audre.storage.locks import Ownership
from audre.storage.tables import (
    PublicationRow,
    RecordObservationRow,
    RecordRow,
    RevisionRow,
    TargetResolutionRow,
)


class PublicationContext(Contract):
    """Permanent provenance for a whole-plan commit, independent of audit retention."""

    run_id: RunId
    attempt_id: AttemptId
    profile: Name
    plan: Name


class PublicationResult(Contract):
    """Summarize changes made by one successfully committed plan."""

    publication_id: int
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    record_ids: list[int] = Field(default_factory=list)


class Publisher:
    """Reconcile temporary records against current committed values under ownership."""

    metadata_fields = (
        "source_url",
        "source_posted_at",
        "source_modified_at",
        "source_parent_identity",
    )

    def __init__(self, database: Database, identities: IdentityResolver | None = None) -> None:
        self.database = database
        self.ownership = Ownership(database)
        self.identities = identities or IdentityResolver()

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
    ) -> PublicationResult:
        """Atomically publish records, versions, identities and observation provenance.

        :raises AudreError: For cancellation, invalid hierarchy or an identity collision.
        :raises ConfigurationError: For undeclared entities or invalid payload/schema metadata.
        """
        observed = [record.model_copy(deep=True) for record in records]
        definitions = {name: entity.model_copy(deep=True) for name, entity in entities.items()}
        if any(name != entity.name for name, entity in definitions.items()):
            raise ConfigurationError("Entity mapping keys must match their declared names")
        if any(record.entity not in definitions for record in observed):
            raise ConfigurationError("Collected record refers to an undeclared entity")
        seen: set[tuple[str, str]] = set()
        for record in observed:
            key = (record.entity, record.source_identity)
            if key in seen:
                raise AudreError("One attempt collected the same entity identity more than once")
            seen.add(key)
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
                    published_at=now,
                )
                session.add(publication)
                session.flush()
                result = PublicationResult(publication_id=publication.id)
                for record in observed:
                    self._check_cancelled(cancellation)
                    self._reconcile(session, record, definitions[record.entity], result, now)
                self._targets(session, targets, observed, result.publication_id)
                self._check_cancelled(cancellation)
            return result

    def _targets(
        self,
        session: Session,
        targets: Sequence[TargetResolution],
        records: Sequence[CollectedRecord],
        publication_id: int,
    ) -> None:
        """Publish only aliases supported by this batch, atomically with their records."""
        observed = {(record.entity, record.target) for record in records}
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

    def _reconcile(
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
            parent = self._parent(session, entity.name, parent_identity, existing)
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
        self, session: Session, entity: str, identity: str | None, existing: RecordRow | None
    ) -> RecordRow | None:
        """Require a published or earlier-in-attempt parent and reject ancestor cycles."""
        if identity is None:
            return None
        parent = self._find(session, entity, identity)
        if parent is None:
            raise AudreError("Parent must be in this entity and published or collected earlier")
        visited = {existing.id} if existing is not None else set()
        current: RecordRow | None = parent
        while current is not None:
            if current.id in visited:
                raise AudreError("Record parent cycle or self-link")
            visited.add(current.id)
            current = (
                session.get(RecordRow, current.parent_id) if current.parent_id is not None else None
            )
            if current is not None and current.entity != entity:
                raise AudreError("Cross-entity record parent")
        return parent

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
            "target": row.target,
            "source_url": row.source_url,
            "source_posted_at": row.source_posted_at.isoformat() if row.source_posted_at else None,
            "source_modified_at": (
                row.source_modified_at.isoformat() if row.source_modified_at else None
            ),
            "content_changed_at": row.content_changed_at.isoformat(),
        }
