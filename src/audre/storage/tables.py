"""Portable relational metadata, publication, audit and authentication tables."""

from __future__ import annotations

from sqlalchemy.types import TypeEngine

from sqlalchemy import Constraint

from typing import Any, ClassVar, cast

from typing import override

from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from audre.domain.contracts import JsonObject


class UTCDateTime(TypeDecorator[datetime]):
    """Normalize aware instants and restore UTC after SQLite's naive decoding."""

    impl: TypeEngine[datetime] | type[TypeEngine[datetime]] = DateTime(timezone=True)
    cache_ok: bool | None = True

    @override
    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[datetime]:
        """Preserve microseconds on every supported backend."""
        return dialect.type_descriptor(
            DATETIME(fsp=6) if dialect.name in {"mysql", "mariadb"} else DateTime(timezone=True)
        )

    @override
    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        """Reject ambiguous local times before any database write."""
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("database timestamps must be timezone-aware")
        return value.astimezone(UTC)

    @override
    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        """Return UTC-aware values consistently across database drivers."""
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    """Declarative base with stable names for portable migration constraints."""

    metadata: ClassVar[MetaData] = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class EntityRow(Base):
    """A configured data namespace, usable for grants before collection."""

    __tablename__: str = "entities"
    name: Mapped[str] = mapped_column(String(100), primary_key=True)


class EntitySchemaRow(Base):
    """Immutable schema/meaning snapshot for interpreting a record version."""

    __tablename__: str = "entity_schemas"
    entity: Mapped[str] = mapped_column(ForeignKey("entities.name"), primary_key=True)
    version: Mapped[str] = mapped_column(String(100), primary_key=True)
    definition: Mapped[JsonObject] = mapped_column(JSON)
    definition_digest: Mapped[str] = mapped_column(String(64))


class PublicationRow(Base):
    """Permanent provenance independent of expiring diagnostic run/attempt rows."""

    __tablename__: str = "publications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    attempt_id: Mapped[str] = mapped_column(String(36), unique=True)
    parent_attempt_id: Mapped[str | None] = mapped_column(String(36), index=True)
    target: Mapped[str | None] = mapped_column(Text)
    inserted: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    unchanged: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    profile: Mapped[str] = mapped_column(String(100), index=True)
    plan: Mapped[str] = mapped_column(String(100))
    published_at: Mapped[datetime] = mapped_column(UTCDateTime())


class TargetResolutionRow(Base):
    """Committed target aliases; never execution position or uncommitted traversal state."""

    __tablename__: str = "target_resolutions"
    entity: Mapped[str] = mapped_column(ForeignKey("entities.name"), primary_key=True)
    requested_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    requested: Mapped[str] = mapped_column(Text)
    resolved: Mapped[str] = mapped_column(Text)
    publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id"))


class TargetRow(Base):
    """Current descriptive metadata within an entity's canonical site target namespace."""

    __tablename__: str = "targets"
    __table_args__: tuple[Constraint | Index | dict[str, bool], ...] = (
        UniqueConstraint("entity", "site", "target_digest", name="uq_targets_scope"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity: Mapped[str] = mapped_column(ForeignKey("entities.name"))
    site: Mapped[str] = mapped_column(String(100))
    target_digest: Mapped[str] = mapped_column(String(64))
    canonical_target: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    source_created_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    first_observed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    last_observed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id"))


class TargetMetricRow(Base):
    """One dated measurement per target publication, including unchanged or unavailable counts."""

    __tablename__: str = "target_metrics"
    __table_args__: tuple[Constraint | Index | dict[str, bool], ...] = (
        CheckConstraint("member_count IS NULL OR member_count >= 0", name="nonnegative_members"),
        Index("ix_target_metrics_observed", "target_id", "observed_at"),
    )
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id"), primary_key=True)
    publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id"), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    member_count: Mapped[int | None] = mapped_column(Integer)


class FeedTrackingRow(Base):
    """Atomically committed per-community feed coverage independent of source records."""

    __tablename__: str = "feed_tracking"
    __table_args__: tuple[Constraint | Index | dict[str, bool], ...] = (
        CheckConstraint(
            "newest_timestamp IS NULL OR newest_timestamp <= last_completed_run",
            name="timestamp_within_run",
        ),
    )
    entity: Mapped[str] = mapped_column(ForeignKey("entities.name"), primary_key=True)
    site: Mapped[str] = mapped_column(String(100), primary_key=True)
    target_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    feed: Mapped[str] = mapped_column(String(20), primary_key=True)
    target: Mapped[str] = mapped_column(Text)
    newest_timestamp: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_completed_run: Mapped[datetime] = mapped_column(UTCDateTime())
    publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id"))


class RecordRow(Base):
    """One generic source item with entity-local identity and parent constraints."""

    __tablename__: str = "records"
    __table_args__: tuple[Constraint | Index | dict[str, bool], ...] = (
        UniqueConstraint("entity", "identity_digest", name="uq_record_identity"),
        UniqueConstraint("entity", "id", name="uq_record_entity_id"),
        ForeignKeyConstraint(
            ["entity", "schema_version"], ["entity_schemas.entity", "entity_schemas.version"]
        ),
        ForeignKeyConstraint(["entity", "parent_id"], ["records.entity", "records.id"]),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="not_self_parent").ddl_if(
            dialect=cast(Any, ("sqlite", "postgresql"))
        ),
        Index("ix_record_entity_parent", "entity", "parent_id"),
        Index("ix_record_entity_source_time", "entity", "source_posted_at", "id"),
        Index("ix_record_entity_first_time", "entity", "first_published_at", "id"),
        Index("ix_record_entity_changed_time", "entity", "content_changed_at", "id"),
        {"sqlite_autoincrement": True},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity: Mapped[str] = mapped_column(String(100))
    identity_digest: Mapped[str] = mapped_column(String(64))
    source_identity: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[int | None] = mapped_column(Integer)
    source_parent_identity: Mapped[str | None] = mapped_column(Text)
    source_root_identity: Mapped[str | None] = mapped_column(Text)
    parent_unavailable_reason: Mapped[Literal["deleted", "removed", "unavailable"] | None] = (
        mapped_column(String(24))
    )
    parent_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    target: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text)
    source_posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    source_modified_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    retrieved_at: Mapped[datetime] = mapped_column(UTCDateTime())
    first_published_at: Mapped[datetime] = mapped_column(UTCDateTime())
    content_changed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    schema_version: Mapped[str] = mapped_column(String(100))
    payload: Mapped[JsonObject] = mapped_column(JSON)
    first_publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id"))
    last_publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id"))


class SearchIndexRow(Base):
    """Persist installation identity and an unfinished remote mutation independently of records."""

    __tablename__: str = "search_index"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str] = mapped_column(String(64), unique=True)
    endpoint: Mapped[str | None] = mapped_column(Text)
    task_id: Mapped[int | None] = mapped_column(Integer)
    task_stamp: Mapped[str | None] = mapped_column(String(100))
    action: Mapped[str | None] = mapped_column(String(20))
    submitted: Mapped[JsonObject] = mapped_column(JSON, default=dict)


class SearchRecordRow(Base):
    """Retain desired state and deletion tombstones even after source records are removed."""

    __tablename__: str = "search_records"
    record_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity: Mapped[str] = mapped_column(String(100), index=True)
    desired: Mapped[str | None] = mapped_column(String(64))
    confirmed: Mapped[str | None] = mapped_column(String(64))
    projection_version: Mapped[int] = mapped_column(Integer)
    failure: Mapped[str | None] = mapped_column(String(200))


class RecordObservationRow(Base):
    """Permanent collection provenance, including recollection by other profiles."""

    __tablename__: str = "record_observations"
    record_id: Mapped[int] = mapped_column(ForeignKey("records.id"), primary_key=True)
    publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id"), primary_key=True)
    source_posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    first_published_at: Mapped[datetime] = mapped_column(UTCDateTime())
    content_changed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    first_seen: Mapped[bool] = mapped_column(Boolean)
    content_changed: Mapped[bool] = mapped_column(Boolean)


class RevisionRow(Base):
    """Previous record content retained by version policy, outside audit retention."""

    __tablename__: str = "record_revisions"
    __table_args__: tuple[Constraint | Index | dict[str, bool], ...] = (
        ForeignKeyConstraint(
            ["entity", "schema_version"], ["entity_schemas.entity", "entity_schemas.version"]
        ),
        ForeignKeyConstraint(["entity", "record_id"], ["records.entity", "records.id"]),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_id: Mapped[int] = mapped_column(Integer, index=True)
    entity: Mapped[str] = mapped_column(String(100))
    schema_version: Mapped[str] = mapped_column(String(100))
    snapshot: Mapped[JsonObject] = mapped_column(JSON)
    replaced_at: Mapped[datetime] = mapped_column(UTCDateTime())
    publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id"))


class MaintenanceGuardRow(Base):
    """Coordinate collectors and exclusive maintenance on server databases."""

    __tablename__: str = "maintenance_guard"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class RunRow(Base):
    """Expirable profile-run audit state, never durable execution state."""

    __tablename__: str = "runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    profile: Mapped[str] = mapped_column(String(100), index=True)
    config_reference: Mapped[str] = mapped_column(Text)
    owner_pid: Mapped[int] = mapped_column(Integer)
    owner_host: Mapped[str] = mapped_column(String(255))
    owner_token: Mapped[str] = mapped_column(String(100))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    outcome: Mapped[str] = mapped_column(String(30))
    record_level: Mapped[str] = mapped_column(String(10), default="debug", server_default="debug")


class AttemptRow(Base):
    """Plan or target audit status, without resumable collection state."""

    __tablename__: str = "attempts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    plan: Mapped[str] = mapped_column(String(100))
    parent_attempt_id: Mapped[str | None] = mapped_column(String(36), index=True)
    target: Mapped[str | None] = mapped_column(Text)
    target_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    outcome: Mapped[str] = mapped_column(String(30))


class AttemptEntityRow(Base):
    """Explicit authorization scope for a plan attempt."""

    __tablename__: str = "attempt_entities"
    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("attempts.id", ondelete="CASCADE"), primary_key=True
    )
    entity: Mapped[str] = mapped_column(ForeignKey("entities.name"), primary_key=True)


class EventStreamRow(Base):
    """Retain generation and committed event position independently of event retention."""

    __tablename__: str = "event_stream"
    __table_args__: tuple[Constraint | Index | dict[str, bool], ...] = (
        CheckConstraint("id = 1", name="singleton"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    generation: Mapped[str] = mapped_column(String(36))
    high_water: Mapped[int] = mapped_column(Integer, default=0)
    cursor_key: Mapped[str] = mapped_column(String(44))


class EventGapRow(Base):
    """Record compact deletion intervals with minimal scope and no event contents."""

    __tablename__: str = "event_gaps"
    __table_args__: tuple[Constraint | Index | dict[str, bool], ...] = (
        CheckConstraint("first_id <= last_id", name="ordered_interval"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    first_id: Mapped[int] = mapped_column(Integer, index=True)
    last_id: Mapped[int] = mapped_column(Integer, index=True)
    scope_key: Mapped[str] = mapped_column(String(64), index=True)
    entities: Mapped[list[str]] = mapped_column(JSON)


class EventRow(Base):
    """Sanitized historical diagnostics committed independently of publication."""

    __tablename__: str = "events"
    __table_args__: tuple[Constraint | Index | dict[str, bool], ...] = (
        Index("ix_events_run_id_id", "run_id", "id"),
        Index("ix_events_operation_id", "operation", "id"),
        Index("ix_events_attempt_id_id", "attempt_id", "id"),
        {"sqlite_autoincrement": True},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    attempt_id: Mapped[str | None] = mapped_column(ForeignKey("attempts.id", ondelete="SET NULL"))
    profile: Mapped[str | None] = mapped_column(String(100), index=True)
    plan: Mapped[str | None] = mapped_column(String(100))
    step: Mapped[str | None] = mapped_column(String(100))
    site: Mapped[str | None] = mapped_column(String(100))
    severity: Mapped[str] = mapped_column(String(10), index=True)
    category: Mapped[str | None] = mapped_column(String(40))
    operation: Mapped[str] = mapped_column(String(255))
    message: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str | None] = mapped_column(String(30))
    retry_number: Mapped[int | None] = mapped_column(Integer)
    next_retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    details: Mapped[JsonObject] = mapped_column(JSON)


class EventEntityRow(Base):
    """Entity-scoped event details, filterable before exposing remote summaries."""

    __tablename__: str = "event_entities"
    event_id: Mapped[int] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), primary_key=True
    )
    entity: Mapped[str] = mapped_column(ForeignKey("entities.name"), primary_key=True)
    details: Mapped[JsonObject] = mapped_column(JSON)


class ArtifactRow(Base):
    """Managed evidence metadata surviving file expiry until audit cleanup."""

    __tablename__: str = "artifacts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("events.id", ondelete="SET NULL"))
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    relative_path: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    availability: Mapped[str] = mapped_column(String(20))
    active: Mapped[bool] = mapped_column(Boolean, default=False)


class UserRow(Base):
    """Stable local account subject and credential revocation generation."""

    __tablename__: str = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    credential_version: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class GrantRow(Base):
    """Explicit entity grants; deleting accounts never deletes entity content."""

    __tablename__: str = "user_grants"
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    entity: Mapped[str] = mapped_column(ForeignKey("entities.name"), primary_key=True)


class OAuthClientRow(Base):
    """Persist OAuth registration metadata and a client-secret hash where used."""

    __tablename__: str = "oauth_clients"
    client_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    client_secret_hash: Mapped[str | None] = mapped_column(Text)
    client_metadata: Mapped[JsonObject] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())


class OAuthCodeRow(Base):
    """One-use authorization codes stored by digest for Authlib grant handling."""

    __tablename__: str = "oauth_codes"
    code_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(
        ForeignKey("oauth_clients.client_id", ondelete="CASCADE")
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    redirect_uri: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    code_challenge: Mapped[str] = mapped_column(String(128))
    code_challenge_method: Mapped[str] = mapped_column(String(10))
    resource: Mapped[str] = mapped_column(Text)
    credential_version: Mapped[int] = mapped_column(Integer)


class OAuthTokenRow(Base):
    """Opaque token digests with resource binding, expiry and revocation state."""

    __tablename__: str = "oauth_tokens"
    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    refresh_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    client_id: Mapped[str] = mapped_column(
        ForeignKey("oauth_clients.client_id", ondelete="CASCADE")
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    scope: Mapped[str] = mapped_column(Text)
    issuer: Mapped[str] = mapped_column(Text)
    resource: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    refresh_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    credential_version: Mapped[int] = mapped_column(Integer)


class ServiceSecretRow(Base):
    """Service-owned signing/session material protected by installation access."""

    __tablename__: str = "service_secrets"
    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
