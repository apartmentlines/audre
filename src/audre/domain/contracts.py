"""Define transport-independent, validated configuration and execution values."""

from __future__ import annotations

from typing import ClassVar

from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

from audre.domain.errors import ErrorCategory
from audre.domain.severity import SeverityName

type Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]*$", max_length=100)]
type Nonempty = Annotated[str, StringConstraints(min_length=1)]
type JsonObject = dict[str, JsonValue]


class Contract(BaseModel):
    """Reject unknown fields and validate assignment at every public boundary."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", validate_assignment=True)


class Outcome(StrEnum):
    """Execution states; waiting and deferred login are never failed plans."""

    PENDING = "pending"
    RUNNING = "running"
    RETRYING = "retrying"
    AWAITING_LOGIN = "awaiting_login"
    DEFERRED = "deferred"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"

    @property
    def terminal(self) -> bool:
        """Return whether this attempt can no longer continue in process."""
        return self in {
            self.DEFERRED,
            self.SUCCEEDED,
            self.FAILED,
            self.CANCELLED,
            self.INTERRUPTED,
        }


class Profile(Contract):
    """Select ordered plans and independent execution preferences."""

    name: Name
    plans: list[Name]
    execution_mode: Literal["sequential", "parallel"] = "sequential"
    pacing: Literal["human", "fast"] = "human"
    headless: bool = True

    @model_validator(mode="after")
    def unique_plans(self) -> Self:
        """Reject repeated plan identities within one invocation."""
        if len(set(self.plans)) != len(self.plans):
            raise ValueError("plans must be unique")
        return self


class ModelSelection(Contract):
    """Optional independent provider/model overrides; no credentials."""

    provider: Name | None = None
    model: Nonempty | None = None

    def inherit(self, defaults: ModelSelection) -> ModelSelection:
        """Resolve each omitted field independently from application defaults."""
        return ModelSelection(
            provider=self.provider if self.provider is not None else defaults.provider,
            model=self.model if self.model is not None else defaults.model,
        )


class Condition(Contract):
    """Compare a preceding step's output field to one explicit JSON value."""

    step: Name
    field: Nonempty
    equals: JsonValue


class Loop(Contract):
    """Repeat a step until its output condition or a finite limit is reached."""

    max_iterations: int = Field(ge=1, le=1000)
    until_field: Nonempty
    equals: JsonValue


class StepDefinition(ModelSelection):
    """An interchangeable Python or AI operation with declared schemas."""

    id: Name
    kind: Literal["python", "ai"]
    implementation: Name
    input_schema: Name
    output_schema: Name
    inputs: JsonObject = Field(default_factory=dict)
    settings: JsonObject = Field(default_factory=dict)
    objective: Nonempty | None = None
    tools: list[Name] = Field(default_factory=list)
    condition: Condition | None = None
    loop: Loop | None = None

    @model_validator(mode="after")
    def ai_objective(self) -> Self:
        """Require an objective for model-controlled work."""
        if self.kind == "ai" and self.objective is None:
            raise ValueError("AI steps require an objective")
        return self


class Plan(Contract):
    """Ordered workflow with explicit independent site and entity references."""

    name: Name
    sites: list[Name] = Field(default_factory=list)
    entities: list[Name] = Field(default_factory=list)
    targets: list[Nonempty] = Field(default_factory=list)
    requires_targets: bool = False
    steps: list[StepDefinition] = Field(min_length=1)

    @model_validator(mode="after")
    def distinct_references(self) -> Self:
        """Reject duplicate steps/sites/entities before creating workers."""
        for name, values in (
            ("sites", self.sites),
            ("entities", self.entities),
            ("steps", [step.id for step in self.steps]),
        ):
            if len(values) != len(set(values)):
                raise ValueError(f"{name} must be unique")
        return self


class IdentityDefinition(Contract):
    """Extract an entity-local identity from named payload fields or a rule."""

    fields: list[Nonempty] = Field(default_factory=list)
    rule: Name | None = None
    include_target: bool = False

    @model_validator(mode="after")
    def one_strategy(self) -> Self:
        """Require exactly one identity strategy with distinct fields."""
        if bool(self.fields) == bool(self.rule):
            raise ValueError("identity requires either fields or a registered rule")
        if len(self.fields) != len(set(self.fields)):
            raise ValueError("identity fields must be unique")
        return self


class PresentationBinding(Contract):
    """Operational display selection, separate from immutable payload schemas."""

    site: Name | None = None
    adapter: Name | None = None
    analytics: Name | None = None


class Entity(Contract):
    """Resolved entity metadata, independent of profiles and site ownership."""

    name: Name
    display_name: Nonempty
    parent: Name | None = None
    schema_version: Nonempty = "1"
    payload_schema: JsonObject
    field_descriptions: dict[str, str] = Field(default_factory=dict)
    identity: IdentityDefinition
    mappings: dict[str, str] = Field(default_factory=dict)
    tracking_policy: Literal["skip", "update", "version"] = "update"
    base_url: str | None = None
    presentation: PresentationBinding | None = None


class RunId(Contract):
    """Strong wrapper preventing accidental substitution of an attempt ID."""

    value: UUID


class AttemptId(Contract):
    """Identify one plan attempt, distinct from the enclosing profile run."""

    value: UUID


class ProfileRun(Contract):
    """Audit identity and state of one invocation; never a resume checkpoint."""

    id: RunId
    profile: Name
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    outcome: Outcome = Outcome.PENDING


class PlanAttempt(Contract):
    """A plan execution or one independently committed target within that plan."""

    id: AttemptId
    run_id: RunId
    plan: Name
    entities: list[Name]
    parent_attempt_id: AttemptId | None = None
    target: Nonempty | None = None
    target_count: int = Field(default=0, ge=0)
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    outcome: Outcome = Outcome.PENDING


class TargetResolution(Contract):
    """Relate a configured target to its observed canonical identity after successful collection."""

    entity: Name
    requested: Nonempty
    resolved: Nonempty


class CollectedRecord(Contract):
    """Temporary explicitly observed values; omitted payload fields stay omitted."""

    entity: Name
    source_identity: Nonempty
    source_parent_identity: Nonempty | None = None
    source_root_identity: Nonempty | None = None
    parent_unavailable_reason: Literal["deleted", "removed", "unavailable"] | None = None
    parent_verified_at: AwareDatetime | None = None
    target: Nonempty
    source_url: str | None = None
    source_posted_at: AwareDatetime | None = None
    source_modified_at: AwareDatetime | None = None
    retrieved_at: AwareDatetime
    schema_version: Nonempty = "1"
    payload: JsonObject

    @model_validator(mode="after")
    def no_self_parent(self) -> Self:
        """Reject direct self-links before publication."""
        if self.source_identity == self.source_parent_identity:
            raise ValueError("a record cannot be its own parent")
        if self.source_parent_identity is None and self.source_root_identity is not None:
            raise ValueError("a root record cannot name an ancestor root")
        if (self.parent_unavailable_reason is None) != (self.parent_verified_at is None):
            raise ValueError("unavailable parent evidence requires both a reason and timestamp")
        if self.parent_unavailable_reason is not None and (
            self.source_parent_identity is None or self.source_root_identity is None
        ):
            raise ValueError("unavailable parents require known parent and root source identities")
        return self


class StoredRecord(CollectedRecord):
    """Published values with AUDRE identity and separate availability times."""

    id: int = Field(gt=0)
    parent_id: int | None = Field(default=None, gt=0)
    parent_status: Literal["root", "resolved", "unavailable"] = "root"
    first_published_at: AwareDatetime
    content_changed_at: AwareDatetime
    run_id: RunId
    attempt_id: AttemptId
    profile: Name
    plan: Name

    @model_validator(mode="after")
    def consistent_parent_status(self) -> Self:
        """Expose an unavailable ancestor distinctly from a true discussion root."""
        status = (
            "root"
            if self.source_parent_identity is None
            else "resolved" if self.parent_id is not None else "unavailable"
        )
        if "parent_status" in self.model_fields_set and self.parent_status != status:
            raise ValueError("parent status contradicts the stored source relationship")
        if status == "unavailable" and self.parent_unavailable_reason is None:
            raise ValueError("unresolved stored parent requires source availability evidence")
        object.__setattr__(self, "parent_status", status)
        return self


class ArtifactReference(Contract):
    """Reference evidence without implying expired files are available."""

    id: UUID
    kind: Literal["screenshot", "snapshot", "trace", "export"]
    availability: Literal["available", "expired", "unavailable"]


class Event(Contract):
    """Diagnostic input; redaction must happen before any persistence/export."""

    occurred_at: AwareDatetime
    severity: SeverityName
    operation: Nonempty
    message: str
    category: ErrorCategory | None = None
    run_id: RunId | None = None
    attempt_id: AttemptId | None = None
    step: Name | None = None
    site: Name | None = None
    profile: Name | None = None
    plan: Name | None = None
    entities: list[Name] = Field(default_factory=list)
    outcome: Outcome | None = None
    retry_number: int | None = Field(default=None, ge=0)
    next_retry_at: AwareDatetime | None = None
    details: JsonObject = Field(default_factory=dict)
    entity_details: dict[Name, JsonObject] = Field(default_factory=dict)
    artifacts: list[ArtifactReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def warning_semantics(self) -> Self:
        """Preserve warning and run/attempt correlation invariants."""
        if self.category == ErrorCategory.AUTHENTICATION and self.severity != "warning":
            raise ValueError("authentication interruptions require warning severity")
        if self.attempt_id is not None and self.run_id is None:
            raise ValueError("attempt events require the enclosing run_id")
        if set(self.entity_details) - set(self.entities):
            raise ValueError("entity_details must belong to the event's declared entities")
        return self
