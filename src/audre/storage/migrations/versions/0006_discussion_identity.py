"""Move recognized starter discussion records to stable post/comment source namespaces."""

from __future__ import annotations

from sqlalchemy.sql.base import ReadOnlyColumnCollection

import copy
import hashlib
import json
from typing import Any

from alembic import op
import sqlalchemy as sa
from sqlalchemy.engine import Connection

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


class DiscussionIdentityMigration:
    """Transform only the exact starter representation and preserve permanent record IDs."""

    entities: tuple[str, ...] = ("facebook_groups", "reddit_subreddits")

    def __init__(self, connection: Connection) -> None:
        self.connection: Connection = connection
        metadata = sa.MetaData()
        self.records: sa.Table[ReadOnlyColumnCollection[str, sa.Column[Any]]] = sa.Table(
            "records", metadata, autoload_with=connection
        )
        self.schemas: sa.Table[ReadOnlyColumnCollection[str, sa.Column[Any]]] = sa.Table(
            "entity_schemas", metadata, autoload_with=connection
        )
        self.revisions: sa.Table[ReadOnlyColumnCollection[str, sa.Column[Any]]] = sa.Table(
            "record_revisions", metadata, autoload_with=connection
        )

    @staticmethod
    def definition(entity: str, version: str) -> dict[str, Any]:
        """Pin the known source/target schemas independently of future application changes."""
        value: dict[str, Any] = {
            "entity": entity,
            "schema_version": version,
            "payload_schema": {
                "type": "object",
                "required": ["id", "kind", "content"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "kind": {"enum": ["post", "comment", "reply"]},
                    "content": {"type": ["string", "null"]},
                    "author": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "name": {"type": ["string", "null"]},
                            "url": {"type": ["string", "null"]},
                        },
                    },
                },
            },
            "field_descriptions": {
                "id": "Source item identifier within the target and item type",
                "kind": "Post, comment or reply",
                "content": "Observed text; null only when the source explicitly has no accessible text",
                "author": "Observed public author details; omitted fields were not collected",
            },
        }
        if version == "2":
            value["payload_schema"]["required"] = ["id", "node_type", "kind", "content"]
            value["payload_schema"]["properties"]["node_type"] = {"enum": ["post", "comment"]}
            value["field_descriptions"][
                "node_type"
            ] = "Stable source namespace: post or comment, including replies"
        return value

    @staticmethod
    def digest(value: str) -> str:
        """Use the publisher's portable SHA-256 identity indexing."""
        return hashlib.sha256(value.encode()).hexdigest()

    @staticmethod
    def identity(target: str, kind: str, identifier: str) -> str:
        """Encode reply identity independently of nesting level."""
        return json.dumps(
            [target, "post" if kind == "post" else "comment", identifier],
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )

    def reference(self, value: str | None, target: str) -> str | None:
        """Translate even known-but-unavailable source references without inventing records."""
        if value is None:
            return None
        try:
            parts = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Custom discussion identity requires an explicit migration") from exc
        if (
            not isinstance(parts, list)
            or len(parts) != 3
            or parts[0] != target
            or parts[1] not in {"post", "comment", "reply"}
            or not isinstance(parts[2], str)
            or not parts[2]
        ):
            raise RuntimeError("Custom discussion identity requires an explicit migration")
        return self.identity(target, parts[1], parts[2])

    def upgrade(self) -> None:
        """Verify each complete namespace before rewriting any of its records."""
        for entity in self.entities:
            rows = [
                dict(row)
                for row in self.connection.execute(
                    sa.select(self.records).where(self.records.c.entity == entity)
                ).mappings()
            ]
            if not rows:
                continue
            old = self.connection.execute(
                sa.select(self.schemas.c.definition).where(
                    self.schemas.c.entity == entity,
                    self.schemas.c.version == "1",
                )
            ).scalar_one_or_none()
            if old != self.definition(entity, "1") or any(
                row["schema_version"] != "1" for row in rows
            ):
                raise RuntimeError(
                    f"Entity {entity}: custom discussion schema requires an explicit migration"
                )
            identities: dict[int, str] = {}
            for row in rows:
                payload = row["payload"]
                expected = json.dumps(
                    [row["target"], payload.get("kind"), payload.get("id")],
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                if row["source_identity"] != expected:
                    raise RuntimeError(
                        f"Entity {entity}: custom identity requires an explicit migration"
                    )
                identities[row["id"]] = self.reference(expected, row["target"]) or ""
            if len(set(identities.values())) != len(rows):
                raise RuntimeError(
                    f"Entity {entity}: discussion identity collision; migration refused"
                )
            self.ensure_schema(entity)
            by_id = {row["id"]: row for row in rows}
            for row in rows:
                payload = copy.deepcopy(row["payload"])
                payload["node_type"] = "post" if payload["kind"] == "post" else "comment"
                root = self.root(row, by_id, identities)
                self.connection.execute(
                    self.records.update()
                    .where(self.records.c.id == row["id"])
                    .values(
                        source_identity=identities[row["id"]],
                        identity_digest=self.digest(identities[row["id"]]),
                        source_parent_identity=self.reference(
                            row["source_parent_identity"], row["target"]
                        ),
                        source_root_identity=root,
                        payload=payload,
                        schema_version="2",
                    )
                )
            self.translate_revisions(entity)

    def root(
        self, row: dict[str, Any], rows: dict[int, dict[str, Any]], identities: dict[int, str]
    ) -> str | None:
        """Resolve the root through preserved local IDs, checking target scope and cycles."""
        if row["source_parent_identity"] is None:
            return None
        current = row
        visited: set[int] = set()
        while current["parent_id"] is not None:
            if current["id"] in visited:
                raise RuntimeError("Discussion identity migration found an ancestor cycle")
            visited.add(current["id"])
            current = rows[current["parent_id"]]
            if current["target"] != row["target"]:
                raise RuntimeError("Discussion identity migration found a cross-target parent")
        if current["source_parent_identity"] is not None:
            reference = current["source_root_identity"]
            if reference is None:
                raise RuntimeError("Discussion identity migration found unknown root ancestry")
            return self.reference(reference, row["target"])
        return identities[current["id"]]

    def ensure_schema(self, entity: str) -> None:
        """Preserve the immutable first schema and register the exact second version."""
        definition = self.definition(entity, "2")
        existing = self.connection.execute(
            sa.select(self.schemas.c.definition).where(
                self.schemas.c.entity == entity,
                self.schemas.c.version == "2",
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing != definition:
                raise RuntimeError(f"Entity {entity}: schema version 2 is already used differently")
            return
        self.connection.execute(
            self.schemas.insert().values(
                entity=entity,
                version="2",
                definition=definition,
                definition_digest=self.digest(
                    json.dumps(definition, sort_keys=True, ensure_ascii=False, allow_nan=False)
                ),
            )
        )

    def translate_revisions(self, entity: str) -> None:
        """Retain historical payload/schema snapshots while translating their source references."""
        for revision_row in self.connection.execute(
            sa.select(self.revisions).where(self.revisions.c.entity == entity)
        ).mappings():
            snapshot = copy.deepcopy(revision_row["snapshot"])
            target = snapshot.get("target")
            if not isinstance(target, str):
                raise RuntimeError("Discussion revision has no target scope")
            for name in ("source_parent_identity", "source_root_identity"):
                if name in snapshot:
                    snapshot[name] = self.reference(snapshot[name], target)
            self.connection.execute(
                self.revisions.update()
                .where(self.revisions.c.id == revision_row["id"])
                .values(snapshot=snapshot)
            )


def upgrade() -> None:
    """Convert recognized starter data without rewriting arbitrary custom namespaces."""
    DiscussionIdentityMigration(op.get_bind()).upgrade()


def downgrade() -> None:
    """Refuse lossy reversal once migrated discussion records exist."""
    connection = op.get_bind()
    records = sa.table("records", sa.column("entity"), sa.column("schema_version"))
    if (
        connection.execute(
            sa.select(records.c.entity)
            .where(
                records.c.entity.in_(DiscussionIdentityMigration.entities),
                records.c.schema_version == "2",
            )
            .limit(1)
        ).first()
        is not None
    ):
        raise RuntimeError(
            "Discussion identities cannot be downgraded while migrated records exist"
        )
