"""Define detached schema snapshots and structured, transport-independent content."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import Field, JsonValue

from audre.domain.contracts import Contract, Entity, JsonObject, Name, StoredRecord

type RecordKind = Literal["post", "comment", "reply", "record"]


class SchemaContext(Contract):
    """Keep published schema meaning separate from optional operational metadata."""

    entity: Name
    schema_version: str
    payload_schema: JsonObject
    field_descriptions: dict[str, str] = Field(default_factory=dict)
    current_entity: Entity | None = None

    @classmethod
    def from_snapshot(
        cls, definition: JsonObject, current_entity: Entity | None = None
    ) -> SchemaContext:
        """Detach the immutable published definition from storage and caller values."""
        return cls.model_validate({**definition, "current_entity": current_entity}).model_copy(
            deep=True
        )


class Author(Contract):
    """Observed public identity; URL validation is shared by all renderers."""

    name: str | None = None
    url: str | None = None


class Attachment(Contract):
    """An explicitly observed media link, never an inferred or fetched embed."""

    label: str
    url: str
    media_kind: str = "link"


class DisplayField(Contract):
    """Preserve JSON value types, including explicit null, zero and empty text."""

    name: str
    label: str
    value: JsonValue
    truncated: bool = False


class DisplayMetric(Contract):
    """A measured value with its source-specific meaning and unit."""

    name: str
    label: str
    value: int | float
    unit: str


class PresentedContent(Contract):
    """Pure display data without authority over record identity or relationships."""

    kind: RecordKind = "record"
    title: str | None = None
    body: str | None = None
    author: Author | None = None
    attachments: list[Attachment] = Field(default_factory=list)
    metrics: list[DisplayMetric] = Field(default_factory=list)
    extra_fields: list[DisplayField] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)


class PresentationAdapter(Protocol):
    """Translate detached values without I/O or changes to the supplied input."""

    @property
    def name(self) -> str:
        """Return the logical registration name."""
        ...

    def supports(self, schema: SchemaContext) -> bool:
        """Check the stored version and structure before interpreting its payload."""
        ...

    def present(self, record: StoredRecord, schema: SchemaContext) -> PresentedContent:
        """Map one record to plain values; return no HTML or transport objects."""
        ...
