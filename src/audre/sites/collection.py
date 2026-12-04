"""Normalize source items and verified ancestry through entity metadata."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal, Self

from pydantic import AwareDatetime, model_validator

from audre.config.entities import IdentityResolver, PayloadValidator
from audre.domain.contracts import CollectedRecord, Contract, Entity, JsonObject, Nonempty
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.interfaces import IdentityResolution


class SourceReference(Contract):
    """Identify a source item independently from an entity's identity encoding."""

    kind: Literal["post", "comment", "reply"]
    id: Nonempty

    @property
    def key(self) -> tuple[str, str]:
        """Keep post/comment namespaces distinct while replies retain comment identity."""
        return self.node_type, self.id

    @property
    def node_type(self) -> Literal["post", "comment"]:
        """Describe platform identity without depending on an ancestor's nesting level."""
        return "post" if self.kind == "post" else "comment"


class SourceItem(SourceReference):
    """Only explicitly observed payload fields, with the immediate source parent."""

    parent: SourceReference | None = None
    root: SourceReference | None = None
    parent_unavailable_reason: Literal["deleted", "removed", "unavailable"] | None = None
    parent_verified_at: AwareDatetime | None = None
    payload: JsonObject
    url: str | None = None
    posted_at: AwareDatetime | None = None
    posted_precision: Literal["exact", "second"] = "exact"
    modified_at: AwareDatetime | None = None
    observed_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def consistent_structure(self) -> Self:
        """Posts are roots and every comment/reply has a distinct, typed parent."""
        if self.payload.get("id") != self.id or self.payload.get("kind") != self.kind:
            raise ValueError("Source identity must agree with its payload")
        if (
            self.posted_precision == "second"
            and self.posted_at is not None
            and self.posted_at.microsecond
        ):
            raise ValueError("Whole-second source precision cannot include a fractional timestamp")
        if (self.kind == "post") != (self.parent is None):
            raise ValueError("Only posts may be roots")
        if self.root is not None and (self.root.kind != "post" or self.kind == "post"):
            raise ValueError("A child root reference must identify a post")
        if (self.parent_unavailable_reason is None) != (self.parent_verified_at is None):
            raise ValueError("Unavailable parent evidence requires a reason and timestamp")
        if self.parent_unavailable_reason is not None and (
            self.parent is None or self.root is None
        ):
            raise ValueError("Unavailable ancestry requires explicit parent and root references")
        if self.parent is not None:
            if self.parent.key == self.key:
                raise ValueError("Source item cannot parent itself")
            if (self.kind == "comment") != (self.parent.kind == "post"):
                raise ValueError("Comments parent to posts; replies parent to comments or replies")
        return self


class RecordNormalizer:
    """Apply configured identity/schema rules and emit parents before their children."""

    def __init__(self, entity: Entity, identities: IdentityResolution | None = None) -> None:
        self.entity: Entity = entity
        self.identities: IdentityResolution = identities or IdentityResolver()
        self.payloads: PayloadValidator = PayloadValidator(entity)

    def validate_entity(self) -> None:
        """Reject incompatible source schemas and depth-dependent identities before browsing.

        References must resolve from source type and ID alone, without requiring
        content or the nesting depth of an unavailable ancestor. Custom rules
        remain supported when they satisfy this source contract.
        """
        definition = self.entity.identity
        if definition.rule is None and (
            set(definition.fields) != {"node_type", "id"} or not definition.include_target
        ):
            raise ConfigurationError(
                f"Entity {self.entity.name}: discussion identity requires node_type, id and target; unavailable ancestor fields cannot be used"
            )
        properties = self.entity.payload_schema.get("properties")
        if not isinstance(properties, dict) or "node_type" not in properties:
            raise ConfigurationError(
                f"Entity {self.entity.name}: discussion schema must declare node_type"
            )

    def records(
        self,
        items: Sequence[SourceItem],
        target: str,
        retrieved_at: datetime,
        *,
        known_records: Mapping[tuple[str, str], CollectedRecord] | None = None,
    ) -> list[CollectedRecord]:
        """Normalize a complete observed hierarchy without publishing or inventing parents.

        :raises AudreError: For inconsistent duplicates, missing parents or cycles.
        """
        known = dict(known_records or {})
        if any(
            record.entity != self.entity.name or record.target != target
            for record in known.values()
        ):
            raise AudreError("Known parent records belong to a different entity or target")
        sources: dict[tuple[str, str], SourceItem] = {}
        for item in items:
            previous = sources.get(item.key)
            sources[item.key] = self.merge(previous, item) if previous is not None else item
        identities = {
            key: self.identities.resolve(self.entity, self.payload(item), target)
            for key, item in sources.items()
        }
        if any(
            identities[key] != self.reference_identity(item, target)
            for key, item in sources.items()
        ):
            raise ConfigurationError(
                f"Entity {self.entity.name}: observed identity contradicts source reference"
            )
        if len(set(identities.values())) != len(identities):
            raise AudreError("Entity identity rules collapse distinct source items")
        records: list[CollectedRecord] = []
        emitted: set[tuple[str, str]] = set()
        roots: dict[tuple[str, str], str] = {}
        pending = dict(sources)
        while pending:
            ready = [
                item
                for item in pending.values()
                if item.parent is None
                or item.parent.key in emitted
                or (
                    item.parent.key not in pending
                    and (item.parent.key in known or item.parent_unavailable_reason is not None)
                )
            ]
            if not ready:
                raise AudreError("Collected hierarchy contains a missing parent or cycle")
            ready.sort(
                key=lambda item: (item.posted_at is None, item.posted_at or retrieved_at, item.key)
            )
            for item in ready:
                parent_identity = None
                root_identity = None
                unavailable = item.parent_unavailable_reason
                verified_at = item.parent_verified_at
                if item.parent is not None:
                    parent_identity = identities.get(item.parent.key)
                    if item.parent.key in roots:
                        root_identity = roots[item.parent.key]
                        unavailable, verified_at = None, None
                    elif item.parent.key in known:
                        parent = known[item.parent.key]
                        parent_identity = parent.source_identity
                        root_identity = parent.source_root_identity or (
                            parent.source_identity
                            if parent.source_parent_identity is None
                            else None
                        )
                        unavailable, verified_at = None, None
                    elif unavailable is not None and item.root is not None:
                        parent_identity = self.reference_identity(item.parent, target)
                        root_identity = self.reference_identity(item.root, target)
                    if root_identity is None or parent_identity is None:
                        raise AudreError("Collected parent lacks verified root context")
                    if item.root is not None and root_identity != self.reference_identity(
                        item.root, target
                    ):
                        raise AudreError("Collected root contradicts the parent chain")
                roots[item.key] = root_identity or identities[item.key]
                records.append(
                    CollectedRecord(
                        entity=self.entity.name,
                        source_identity=identities[item.key],
                        source_parent_identity=parent_identity,
                        source_root_identity=root_identity,
                        parent_unavailable_reason=unavailable,
                        parent_verified_at=verified_at,
                        target=target,
                        source_url=item.url,
                        source_posted_at=item.posted_at,
                        source_modified_at=item.modified_at,
                        retrieved_at=item.observed_at or retrieved_at,
                        schema_version=self.entity.schema_version,
                        payload=self.payloads.create(self.payload(item)),
                    )
                )
                emitted.add(item.key)
                del pending[item.key]
        return records

    def payload(self, item: SourceItem) -> JsonObject:
        """Include stable platform node identity when declared by the entity schema."""
        properties = self.entity.payload_schema.get("properties")
        if isinstance(properties, dict) and "node_type" in properties:
            return item.payload | {"node_type": item.node_type}
        return item.payload

    def reference_identity(self, reference: SourceReference, target: str) -> str:
        """Resolve an unavailable source reference without guessing its content or depth."""
        payload: JsonObject = {"node_type": reference.node_type, "id": reference.id}
        if reference.kind == "post":
            payload["kind"] = "post"
        try:
            return self.identities.resolve(self.entity, payload, target)
        except (ConfigurationError, KeyError) as exc:
            raise ConfigurationError(
                f"Entity {self.entity.name}: identity rules require unavailable ancestor fields"
            ) from exc

    def merge(self, previous: SourceItem, observed: SourceItem) -> SourceItem:
        """Merge compatible observations, or ordered updates, without losing omitted fields."""
        if previous.kind != observed.kind or (previous.parent.key if previous.parent else None) != (
            observed.parent.key if observed.parent else None
        ):
            raise AudreError("Conflicting observations for one source parent relationship")
        if previous.root and observed.root and previous.root.key != observed.root.key:
            raise AudreError("Conflicting observations for one source root")
        precise = None
        if previous.posted_at and observed.posted_at and previous.posted_at != observed.posted_at:
            coarse, fine = (
                (previous, observed)
                if previous.posted_precision == "second"
                else (observed, previous)
            )
            if (
                coarse.posted_precision != "second"
                or fine.posted_at is None
                or coarse.posted_at != fine.posted_at.replace(microsecond=0)
            ):
                raise AudreError("Conflicting observations for one source creation timestamp")
            precise = fine
        before, after = previous, observed
        ordered = (
            previous.observed_at is not None
            and observed.observed_at is not None
            and previous.observed_at != observed.observed_at
        )
        if (
            ordered
            and previous.observed_at is not None
            and observed.observed_at is not None
            and previous.observed_at > observed.observed_at
        ):
            before, after = observed, previous
        merged = self.payloads.update(self.payload(before), self.payload(after))
        if not ordered and merged != self.payloads.update(
            self.payload(after), self.payload(before)
        ):
            raise AudreError("Conflicting observations without distinct observation timestamps")
        values = before.model_dump(exclude_unset=True) | after.model_dump(exclude_unset=True)
        values["payload"] = merged
        if precise is not None:
            values["posted_at"] = precise.posted_at
            values["posted_precision"] = precise.posted_precision
        return SourceItem.model_validate(values)
