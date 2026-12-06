"""Exercise real SQLite migrations, constraints and durable provenance boundaries."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.exc import IntegrityError, StatementError

from audre.domain.contracts import Entity, IdentityDefinition
from audre.domain.errors import ConfigurationError
from audre.storage.catalog import EntityCatalog
from audre.storage.database import Database
from audre.storage.tables import (
    Base,
    EntityRow,
    EntitySchemaRow,
    GrantRow,
    PublicationRow,
    RecordRow,
    RecordObservationRow,
    RunRow,
    UserRow,
)


@pytest.fixture
def entity() -> Entity:
    """A small generic entity, independent of a source website."""
    return Entity(
        name="sample",
        display_name="Sample",
        identity=IdentityDefinition(fields=["id"]),
        payload_schema={"type": "object"},
    )


class StorageFixture:
    """Build explicit valid records for constraint tests without a publication service."""

    def __init__(self, database: Database, entity: Entity) -> None:
        self.database: Database = database
        self.entity: Entity = entity
        self.now: datetime = datetime.now(UTC)
        with database.transaction() as session:
            EntityCatalog().ensure_schema(session, entity)
            publication = PublicationRow(
                run_id=str(uuid4()),
                attempt_id=str(uuid4()),
                profile="default",
                plan="collect",
                published_at=self.now,
            )
            session.add(publication)
            session.flush()
            self.publication_id: int = publication.id

    def record(
        self, identity: str, *, entity: str | None = None, parent_id: int | None = None
    ) -> RecordRow:
        """Return an uncommitted record with separately represented timestamps."""
        return RecordRow(
            entity=entity or self.entity.name,
            identity_digest=hashlib.sha256(identity.encode()).hexdigest(),
            source_identity=identity,
            target="https://example.test/target",
            parent_id=parent_id,
            source_posted_at=None,
            retrieved_at=self.now - timedelta(hours=1),
            first_published_at=self.now,
            content_changed_at=self.now,
            schema_version="1",
            payload={"id": identity},
            first_publication_id=self.publication_id,
            last_publication_id=self.publication_id,
        )


def test_clean_upgrade_idempotence_and_schema_drift(
    database: Database, migration_scripts: ScriptDirectory
) -> None:
    """Migrations create the complete model and safely revisit an existing database."""
    assert set(inspect(database.engine).get_table_names()) == set(Base.metadata.tables) | {
        "alembic_version"
    }
    database.upgrade()
    with database.engine.connect() as connection:
        assert set(connection.scalars(text("SELECT version_num FROM alembic_version"))) == set(
            migration_scripts.get_heads()
        )
        assert connection.scalar(text("PRAGMA foreign_keys")) == 1
        config = database.migration_config()
        config.attributes["connection"] = connection
        command.check(config)


def test_namespace_uniqueness_and_parent_constraints(database: Database, entity: Entity) -> None:
    """The database rejects duplicate identities, missing/cross-entity parents and self-links."""
    fixture = StorageFixture(database, entity)
    with database.transaction() as session:
        root = fixture.record("root")
        session.add(root)
        session.flush()
        root_id = root.id
        other = entity.model_copy(update={"name": "other"})
        EntityCatalog().ensure_schema(session, other)
        session.add(fixture.record("root", entity="other"))
    with pytest.raises(IntegrityError), database.transaction() as session:
        session.add(fixture.record("root"))
    with pytest.raises(IntegrityError), database.transaction() as session:
        session.add(fixture.record("child", parent_id=999999))
    with pytest.raises(IntegrityError), database.transaction() as session:
        session.add(fixture.record("child", entity="other", parent_id=root_id))
    with pytest.raises(IntegrityError), database.transaction() as session:
        stored = session.get(RecordRow, root_id)
        assert stored is not None
        stored.parent_id = root_id
    with database.transaction() as session:
        session.add(fixture.record("child", parent_id=root_id))


def test_rollback_and_retention_do_not_remove_records(database: Database, entity: Entity) -> None:
    """Record provenance survives diagnostic/user deletion and failed transactions."""
    fixture = StorageFixture(database, entity)
    with database.transaction() as session:
        session.add(fixture.record("published"))
        publication = session.get(PublicationRow, fixture.publication_id)
        assert publication is not None
        session.add(
            RunRow(
                id=publication.run_id,
                profile="default",
                config_reference="isolated",
                owner_pid=1,
                owner_host="test",
                owner_token="test",
                started_at=fixture.now,
                outcome="succeeded",
            )
        )
        session.add(UserRow(id="test-user", username="alice", password_hash="test-hash"))
        session.flush()
        session.add(GrantRow(user_id="test-user", entity=entity.name))
    with pytest.raises(RuntimeError), database.transaction() as session:
        session.add(fixture.record("rolled-back"))
        session.flush()
        raise RuntimeError("controlled failure after write")
    with database.transaction() as session:
        session.execute(delete(RunRow))
        session.execute(delete(UserRow))
    with database.read() as session:
        assert list(session.scalars(select(RecordRow.source_identity))) == ["published"]
        assert session.get(PublicationRow, fixture.publication_id) is not None
        assert session.get(EntityRow, entity.name) is not None
        assert list(session.scalars(select(GrantRow))) == []


def test_schema_version_cannot_change_meaning(database: Database, entity: Entity) -> None:
    """Historical metadata remains interpretable after a new version is registered."""
    catalog = EntityCatalog()
    with database.transaction() as session:
        original = catalog.ensure_schema(session, entity).definition
        assert catalog.ensure_schema(session, entity).definition == original
    entity.field_descriptions = {"id": "Changed meaning"}
    with (
        pytest.raises(ConfigurationError, match="new schema_version"),
        database.transaction() as session,
    ):
        catalog.ensure_schema(session, entity)
    entity.schema_version = "2"
    with database.transaction() as session:
        catalog.ensure_schema(session, entity)
    with database.read() as session:
        prior = session.get(EntitySchemaRow, (entity.name, "1"))
        assert prior is not None and prior.definition == original
        assert session.get(EntitySchemaRow, (entity.name, "2")) is not None


def test_utc_round_trip_and_naive_rejection(database: Database, entity: Entity) -> None:
    """SQLite preserves explicit UTC semantics and separate retrieval/publication times."""
    fixture = StorageFixture(database, entity)
    source_time = datetime(2026, 1, 1, 10, tzinfo=timezone(timedelta(hours=2)))
    with database.transaction() as session:
        row = fixture.record("aware")
        row.source_posted_at = source_time
        session.add(row)
    with database.read() as session:
        stored = session.scalar(select(RecordRow))
        assert stored is not None
        assert stored.source_posted_at == datetime(2026, 1, 1, 8, tzinfo=UTC)
        assert stored.retrieved_at < stored.first_published_at
    with pytest.raises(StatementError), database.transaction() as session:
        row = fixture.record("naive")
        row.retrieved_at = datetime(2026, 1, 1)
        session.add(row)


def test_downgrade_and_upgrade_empty_database(database: Database) -> None:
    """The initial migration reverses cleanly and can be reapplied in isolation."""
    with database.engine.begin() as connection:
        config = database.migration_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
    assert inspect(database.engine).get_table_names() == ["alembic_version"]
    database.upgrade()
    assert "records" in inspect(database.engine).get_table_names()


def test_query_metadata_upgrade_preserves_existing_data(database: Database, entity: Entity) -> None:
    """Revision 0002 backfills existing observations without altering record payloads."""
    fixture = StorageFixture(database, entity)
    with database.transaction() as session:
        row = fixture.record("existing")
        session.add(row)
        session.flush()
        session.add(
            RecordObservationRow(
                record_id=row.id,
                publication_id=fixture.publication_id,
                source_posted_at=None,
                first_published_at=fixture.now,
                content_changed_at=fixture.now,
                first_seen=True,
                content_changed=True,
            )
        )
    with database.engine.begin() as connection:
        config = database.migration_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0001")
    database.upgrade()
    with database.read() as session:
        observation = session.scalar(select(RecordObservationRow))
        assert observation is not None and observation.first_seen and observation.content_changed
        assert observation.first_published_at == fixture.now
        assert session.scalar(select(RecordRow.payload)) == {"id": "existing"}
