"""Define synchronous worker-owned capabilities for replaceable components."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from threading import Event as Cancellation
from typing import Protocol

from pydantic import BaseModel, JsonValue

from audre.domain.contracts import (
    AttemptId,
    CollectedRecord,
    Entity,
    Event,
    JsonObject,
    ModelSelection,
    Plan,
    RunId,
    StepDefinition,
    TrackingWindow,
)
from audre.domain.models import ModelCapabilities, ModelRequest, ModelResult


class BrowserOperations(Protocol):
    """Paced browser actions supplied only by the worker owning the session."""

    def navigate(self, url: str) -> None:
        """Navigate with readiness waits and the selected pacing policy."""
        ...

    def click(self, selector: str) -> None:
        """Click through the owner-bound browser facade."""
        ...

    def text(self, selector: str) -> str:
        """Read text without transferring browser objects between workers."""
        ...

    @property
    def url(self) -> str:
        """Return the owning page's current location."""
        ...

    def visible(self, selector: str) -> bool:
        """Check a positive site marker without exporting browser handles."""
        ...

    def fill(self, selector: str, value: str, *, paced: bool = False) -> None:
        """Enter private inputs without logging their values."""
        ...

    def wait_visible(self, selector: str, timeout_ms: float = 15_000) -> None:
        """Wait for actual readiness even with fast pacing."""
        ...


class ResponseMessages(Protocol):
    """Transient response payloads accessible only on the owning browser worker."""

    def drain(self) -> list[str]:
        """Consume response bodies without exporting browser handles."""
        ...


class CollectionBrowserOperations(BrowserOperations, Protocol):
    """Read and expand website content through paced, worker-owned operations."""

    def evaluate(self, expression: str) -> JsonValue:
        """Read structured source data through site-owned code."""
        ...

    def scroll(self, distance: int) -> None:
        """Scroll using the active pacing policy."""
        ...

    def count(self, selector: str) -> int:
        """Count currently loaded elements for bounded traversal."""
        ...

    def wait_until(self, expression: str, timeout_ms: float = 15_000) -> None:
        """Wait for source readiness without disabling waits in fast mode."""
        ...

    def capture_responses(
        self, endpoint: str, *, max_bytes: int = 16_777_216
    ) -> AbstractContextManager[ResponseMessages]:
        """Observe bounded response bodies from normal browser actions."""
        ...


class EventSink(Protocol):
    """Persist redacted events independently of record publication."""

    def emit(self, event: Event) -> None:
        """Persist one event after sanitization."""
        ...


class ModelExecutor(Protocol):
    """Synchronous direct model execution boundary."""

    def request(self, request: ModelRequest) -> ModelResult:
        """Execute one request without executing requested tools itself."""
        ...


class IdentityResolution(Protocol):
    """Resolve entity identities through invocation-supplied field or registered rule policies."""

    def resolve(self, entity: Entity, payload: JsonObject, target: str) -> str:
        """Return a stable identity within the entity namespace."""
        ...


class StepContext(Protocol):
    """Expose invocation data and owned services without publication authority."""

    run_id: RunId
    attempt_id: AttemptId
    profile: str
    configuration: Mapping[str, JsonObject]
    entities: Mapping[str, Entity]
    identities: IdentityResolution
    temporary_directory: Path
    cancellation: Cancellation
    model_selection: ModelSelection
    models: ModelExecutor
    diagnostics: EventSink
    browsers: Mapping[str, CollectionBrowserOperations]
    plan: Plan
    definition: StepDefinition
    settings: JsonObject
    tracking: Mapping[tuple[str, str], TrackingWindow]
    iteration: int
    previous_output: JsonObject | None

    def check_owner(self) -> None:
        """Reject use outside this step's owning worker."""
        ...

    def check(self) -> None:
        """Check worker ownership and cancellation before work."""
        ...

    def with_settings(self, settings: JsonObject) -> StepContext:
        """Bind registered tool settings without transferring worker capabilities."""
        ...


class StepImplementation(Protocol):
    """Execute one validated operation with a replaceable semantic contract."""

    @property
    def input_type(self) -> type[BaseModel]:
        """Declare the implementation's registered input contract."""
        ...

    @property
    def output_type(self) -> type[BaseModel]:
        """Declare the implementation's registered output contract."""
        ...

    def execute(self, inputs: BaseModel, context: StepContext) -> BaseModel:
        """Compute output using only current-worker capabilities."""
        ...


class Site(Protocol):
    """Website mechanics independent of entity metadata and publication."""

    name: str
    login_url: str

    def canonical_target(self, target: str) -> str:
        """Validate and normalize a configured target without browser access."""
        ...

    def open_login(self, browser: BrowserOperations) -> None:
        """Navigate to the site's private interactive login flow."""
        ...

    def authenticated(self, browser: BrowserOperations) -> bool:
        """Verify the site's authenticated state."""
        ...

    def login(self, browser: BrowserOperations, credentials: Mapping[str, str]) -> bool:
        """Attempt a supported login once and report verified success."""
        ...

    def collect(
        self, target: str, settings: JsonObject, context: StepContext
    ) -> Sequence[CollectedRecord]:
        """Return temporary normalized records within configured bounds."""
        ...


class Provider(ModelExecutor, Protocol):
    """Registered model backend implementing AUDRE's contracts."""

    def capabilities(self, model: str) -> ModelCapabilities:
        """Resolve supported features for this specific model."""
        ...
