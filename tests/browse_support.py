"""Build controlled committed data through the public publication mechanism."""

from __future__ import annotations

from datetime import UTC, datetime
from importlib.resources import files
import tomllib
from uuid import uuid4

from audre.config.entities import IdentityResolver
from audre.domain.contracts import AttemptId, CollectedRecord, Entity, JsonObject, RunId
from audre.domain.targets import TargetMetadata
from audre.domain.retrieval import CollectionCompletion, CollectionScope, FeedCompletion
from audre.storage.database import Database
from audre.storage.publication import PublicationContext, PublicationResult, Publisher


class BrowseFixture:
    """Publish independent fixture values without bypassing schema or identity checks."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database
        self.now: datetime = datetime(2026, 1, 10, tzinfo=UTC)
        self.entity: Entity = Entity.model_validate(
            tomllib.loads(
                files("audre.config")
                .joinpath("templates/entities/facebook_groups.toml")
                .read_text()
            )
        )
        self.entity.name = "discussion"
        self.entities: dict[str, Entity] = {self.entity.name: self.entity}

    def identity(self, identity: str, kind: str = "post", target: str = "one") -> str:
        """Compute a complete target-scoped identity exactly as the collector would."""
        return IdentityResolver().resolve(self.entity, {"id": identity, "node_type": kind}, target)

    def record(
        self,
        identity: str,
        *,
        kind: str = "post",
        target: str = "one",
        posted: datetime | None = None,
        parent: str | None = None,
        root: str | None = None,
        unavailable: bool = False,
        content: str | None = "Observed content",
    ) -> CollectedRecord:
        """Parent/root arguments are complete identities, allowing deliberate scope tests."""
        payload: JsonObject = {
            "id": identity,
            "kind": kind,
            "node_type": "post" if kind == "post" else "comment",
            "content": content,
        }
        return CollectedRecord(
            entity=self.entity.name,
            source_identity=IdentityResolver().resolve(self.entity, payload, target),
            source_parent_identity=parent,
            source_root_identity=root,
            parent_unavailable_reason="unavailable" if unavailable else None,
            parent_verified_at=self.now if unavailable else None,
            target=target,
            retrieved_at=self.now,
            source_posted_at=posted,
            schema_version=self.entity.schema_version,
            payload=payload,
        )

    def publish(
        self, records: list[CollectedRecord], *, empty_target: str | None = None
    ) -> PublicationResult:
        """Publish all records and optional verified empty feed evidence in one commit."""
        completions = []
        if empty_target is not None:
            completions.append(
                CollectionCompletion(
                    scope=CollectionScope(
                        entity=self.entity.name, site="fixture", target=empty_target
                    ),
                    requested_target=empty_target,
                    source_target_id=empty_target,
                    run_start=self.now,
                    metadata=TargetMetadata(
                        target=empty_target,
                        observed_at=self.now,
                        name="Fixture",
                        description="",
                        source_created_at=None,
                        member_count=10,
                    ),
                    passes=[
                        FeedCompletion(pass_name="posts", cutoff=self.now, reason="feed_exhausted")
                    ],
                )
            )
        return Publisher(self.database).publish(
            records,
            self.entities,
            PublicationContext(
                run_id=RunId(value=uuid4()),
                attempt_id=AttemptId(value=uuid4()),
                profile="fixture",
                plan="collect",
            ),
            self.now,
            collections=completions,
        )
