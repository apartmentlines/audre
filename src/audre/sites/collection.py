"""Bound discussion collection and normalize source items through entity metadata."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from audre.config.entities import IdentityResolver, PayloadValidator
from audre.domain.contracts import CollectedRecord, Contract, Entity, JsonObject, Nonempty
from audre.domain.errors import AudreError
from audre.domain.interfaces import IdentityResolution


class CollectionBounds(Contract):
    """Finite discovery budgets; source-time windows never prove complete feed coverage."""

    initial_lookback_days: int = Field(default=7, ge=1, le=3650)
    timestamp_overlap_hours: int = Field(default=24, ge=0, le=8760)
    max_posts_per_target: int = Field(default=20, ge=1, le=1000)
    max_comments_per_post: int = Field(default=50, ge=0, le=10000)
    max_scrolls_per_target: int = Field(default=5, ge=0, le=1000)
    max_expansions_per_post: int = Field(default=20, ge=0, le=1000)
    revisit_older_posts: int = Field(default=5, ge=0, le=1000)

    def cutoff(self, now: datetime, since: datetime | None) -> datetime:
        """Include timestamp ties and overlap; retain unknown-dated items conservatively."""
        if now.tzinfo is None or (since is not None and since.tzinfo is None):
            raise ValueError("Collection times must have a timezone")
        return (
            since.astimezone(UTC) - timedelta(hours=self.timestamp_overlap_hours)
            if since is not None
            else now.astimezone(UTC) - timedelta(days=self.initial_lookback_days)
        )


class SourceReference(Contract):
    """Identify a source item independently from an entity's identity encoding."""

    kind: Literal["post", "comment", "reply"]
    id: Nonempty

    @property
    def key(self) -> tuple[str, str]:
        """Keep source kinds distinct even if a site reuses a numeric identifier."""
        return self.kind, self.id


class SourceItem(SourceReference):
    """Only explicitly observed payload fields, with the immediate source parent."""

    parent: SourceReference | None = None
    payload: JsonObject
    url: str | None = None
    posted_at: AwareDatetime | None = None
    modified_at: AwareDatetime | None = None
    observed_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def consistent_structure(self) -> Self:
        """Posts are roots and every comment/reply has a distinct, typed parent."""
        if self.payload.get("id") != self.id or self.payload.get("kind") != self.kind:
            raise ValueError("Source identity must agree with its payload")
        if (self.kind == "post") != (self.parent is None):
            raise ValueError("Only posts may be roots")
        if self.parent is not None:
            if self.parent.key == self.key:
                raise ValueError("Source item cannot parent itself")
            if (self.kind == "comment") != (self.parent.kind == "post"):
                raise ValueError("Comments parent to posts; replies parent to comments or replies")
        return self


class RecordNormalizer:
    """Apply configured identity/schema rules and emit parents before their children."""

    def __init__(self, entity: Entity, identities: IdentityResolution | None = None) -> None:
        self.entity = entity
        self.identities = identities or IdentityResolver()
        self.payloads = PayloadValidator(entity)

    def records(
        self, items: Sequence[SourceItem], target: str, retrieved_at: datetime
    ) -> list[CollectedRecord]:
        """Normalize a complete observed hierarchy without publishing or inventing parents.

        :raises AudreError: For inconsistent duplicates, missing parents or cycles.
        """
        sources: dict[tuple[str, str], SourceItem] = {}
        for item in items:
            previous = sources.get(item.key)
            if previous is not None and previous != item:
                raise AudreError("Conflicting observations for one source item")
            sources[item.key] = item
        identities = {
            key: self.identities.resolve(self.entity, item.payload, target)
            for key, item in sources.items()
        }
        if len(set(identities.values())) != len(identities):
            raise AudreError("Entity identity rules collapse distinct source items")
        records: list[CollectedRecord] = []
        emitted: set[tuple[str, str]] = set()
        pending = dict(sources)
        while pending:
            ready = [
                item
                for item in pending.values()
                if item.parent is None or item.parent.key in emitted
            ]
            if not ready:
                raise AudreError("Collected hierarchy contains a missing parent or cycle")
            ready.sort(
                key=lambda item: (item.posted_at is None, item.posted_at or retrieved_at, item.key)
            )
            for item in ready:
                records.append(
                    CollectedRecord(
                        entity=self.entity.name,
                        source_identity=identities[item.key],
                        source_parent_identity=(
                            identities[item.parent.key] if item.parent is not None else None
                        ),
                        target=target,
                        source_url=item.url,
                        source_posted_at=item.posted_at,
                        source_modified_at=item.modified_at,
                        retrieved_at=item.observed_at or retrieved_at,
                        schema_version=self.entity.schema_version,
                        payload=self.payloads.create(item.payload),
                    )
                )
                emitted.add(item.key)
                del pending[item.key]
        return records
