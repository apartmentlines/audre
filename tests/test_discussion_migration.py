"""Verify starter identity conversion without changing permanent record or publication IDs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import importlib
import json
from pathlib import Path
from uuid import uuid4

from alembic import command
import pytest
from sqlalchemy import func, select, text

from audre.config.entities import EntityLoader, PayloadValidator
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.contracts import AttemptId, CollectedRecord, Entity, IdentityDefinition, RunId
from audre.storage.database import Database
from audre.storage.publication import PublicationContext, Publisher
from audre.storage.tables import EntitySchemaRow, PublicationRow, RecordRow, RevisionRow


class MigrationFixture:
    """Publish first-version data, then restore the migration's starting schema."""

    def __init__(self, database: Database, entity: str = "reddit_subreddits") -> None:
        self.database: Database = database
        module = importlib.import_module(
            "audre.storage.migrations.versions.0006_discussion_identity"
        )
        definition = module.DiscussionIdentityMigration.definition(entity, "1")
        self.entity: Entity = Entity(
            name=entity,
            display_name=entity,
            identity=IdentityDefinition(fields=["kind", "id"], include_target=True),
            payload_schema=definition["payload_schema"],
            field_descriptions=definition["field_descriptions"],
            tracking_policy="version",
        )
        self.target: str = "https://www.reddit.com/r/fixture/"
        self.now: datetime = datetime(2026, 11, 28, tzinfo=UTC)

    def downgrade(self) -> None:
        """Restore revision 0005 after seeding data with the current publisher."""
        with self.database.engine.begin() as connection:
            config = self.database.migration_config()
            config.attributes["connection"] = connection
            command.downgrade(config, "0005")

    def record(
        self, identifier: str, kind: str, parent: tuple[str, str] | None = None
    ) -> CollectedRecord:
        """Encode the source layout that the migration explicitly recognizes."""
        return CollectedRecord(
            entity=self.entity.name,
            source_identity=json.dumps([self.target, kind, identifier], separators=(",", ":")),
            source_parent_identity=(
                json.dumps([self.target, *parent], separators=(",", ":")) if parent else None
            ),
            target=self.target,
            retrieved_at=self.now,
            payload={"id": identifier, "kind": kind, "content": f"content {identifier}"},
        )

    def publish(self, *records: CollectedRecord) -> None:
        """Publish old-format records through the real schema and identity checks."""
        Publisher(self.database).publish(
            records,
            {self.entity.name: self.entity},
            PublicationContext(
                run_id=RunId(value=uuid4()),
                attempt_id=AttemptId(value=uuid4()),
                profile="default",
                plan="collect",
            ),
            self.now,
        )

    def thread(self) -> list[CollectedRecord]:
        """Include a reply to another reply so reference translation is observable."""
        return [
            self.record("root", "post"),
            self.record("a", "comment", ("post", "root")),
            self.record("b", "reply", ("comment", "a")),
            self.record("c", "reply", ("reply", "b")),
        ]


def test_starter_migration_preserves_history_and_matches_generated_schema(
    database: Database, tmp_path: Path
) -> None:
    """Rewrite source namespaces and current payload schemas while preserving historical meaning."""
    del tmp_path
    fixture = MigrationFixture(database)
    records = fixture.thread()
    fixture.publish(*records)
    fixture.now += timedelta(hours=1)
    edited = records[-1].model_copy(update={"payload": records[-1].payload | {"content": "edited"}})
    fixture.publish(edited)
    with database.read() as session:
        before = [
            (row.id, row.parent_id, row.first_publication_id)
            for row in session.scalars(select(RecordRow).order_by(RecordRow.id))
        ]
    fixture.downgrade()
    database.upgrade()
    Initializer().initialize()
    template = EntityLoader(PathResolver().resolve().paths.config_dir).load("reddit_subreddits")
    with database.read() as session:
        rows = list(session.scalars(select(RecordRow).order_by(RecordRow.id)))
        assert [(row.id, row.parent_id, row.first_publication_id) for row in rows] == before
        assert {row.schema_version for row in rows} == {"2"}
        assert [row.payload["node_type"] for row in rows] == [
            "post",
            "comment",
            "comment",
            "comment",
        ]
        assert [row.payload["kind"] for row in rows] == ["post", "comment", "reply", "reply"]
        assert rows[-1].source_parent_identity == rows[-2].source_identity
        assert rows[-1].source_root_identity == rows[0].source_identity
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 2
        revision_row = session.scalar(select(RevisionRow))
        assert revision_row is not None and revision_row.schema_version == "1"
        assert revision_row.snapshot["payload"] == records[-1].payload
        assert revision_row.snapshot["source_parent_identity"] == rows[-2].source_identity
        old_schema = session.get(EntitySchemaRow, (fixture.entity.name, "1"))
        new_schema = session.get(EntitySchemaRow, (fixture.entity.name, "2"))
        assert (
            old_schema is not None
            and old_schema.definition == PayloadValidator(fixture.entity).metadata()
        )
        assert (
            new_schema is not None
            and new_schema.definition == PayloadValidator(template).metadata()
        )
    database.upgrade()


def test_identity_collision_aborts_migration_without_partial_rewrites(database: Database) -> None:
    """A comment and reply sharing one source ID must never collapse silently."""
    fixture = MigrationFixture(database)
    fixture.publish(*fixture.thread(), fixture.record("b", "comment", ("post", "root")))
    fixture.downgrade()
    with pytest.raises(RuntimeError, match="identity collision"):
        database.upgrade()
    with database.read() as session:
        assert session.scalar(text("SELECT version_num FROM alembic_version")) == "0005"
        assert {row.schema_version for row in session.scalars(select(RecordRow))} == {"1"}
        assert session.get(EntitySchemaRow, (fixture.entity.name, "2")) is None


def test_custom_starter_layout_requires_explicit_migration(database: Database) -> None:
    """Do not rewrite a customized schema merely because its entity uses a starter name."""
    fixture = MigrationFixture(database)
    fixture.entity.field_descriptions["content"] = "Custom meaning"
    fixture.publish(*fixture.thread())
    fixture.downgrade()
    with pytest.raises(RuntimeError, match="custom discussion schema"):
        database.upgrade()
    with database.read() as session:
        assert session.scalar(text("SELECT version_num FROM alembic_version")) == "0005"
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 4


def test_custom_entity_namespace_is_untouched(database: Database) -> None:
    """Other entities retain their own identity rules and schema versions."""
    fixture = MigrationFixture(database, "custom_discussion")
    records = fixture.thread()
    fixture.publish(*records)
    fixture.downgrade()
    database.upgrade()
    with database.read() as session:
        rows = list(session.scalars(select(RecordRow).order_by(RecordRow.id)))
        assert [row.source_identity for row in rows] == [
            record.source_identity for record in records
        ]
        assert {row.schema_version for row in rows} == {"1"}
