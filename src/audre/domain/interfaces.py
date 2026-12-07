"""Define synchronous worker-owned capabilities for replaceable components."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from threading import Event as Cancellation
from typing import TYPE_CHECKING, Protocol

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
)
from audre.domain.models import ModelCapabilities, ModelRequest, ModelResult
from audre.domain.retrieval import FeedTracking, TargetCollection

if TYPE_CHECKING:
    from audre.sites.traversal import CollectionAttempt


class BrowserOperations(Protocol):
    """Paced browser actions supplied only by the worker owning the session."""

    def navigate(self, url: str) -> None:
        """Navigate with readiness waits and the selected pacing policy."""
        ...

    def click(self, selector: str | Callable[[], str | None]) -> None:
        """Resolve callable selectors after pacing; skip controls that are no longer actionable."""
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

    def reset(self) -> None:
        """Discard an incomplete capture before restarting a complete read unit."""
        ...


class CollectionBrowserOperations(BrowserOperations, Protocol):
    """Read and expand website content through paced, worker-owned operations."""

    def recover_read[T](self, operation: Callable[[], T]) -> T:
        """Resume a verified read unit after browser-owned rate-limit recovery."""
        ...

    def new_page(self) -> AbstractContextManager[CollectionBrowserOperations]:
        """Retain a secondary page in the same authenticated context and ownership scope."""
        ...

    def renew_page(self) -> None:
        """Replace this read's page while preserving session ownership and site cooldowns."""
        ...

    def restart(self) -> None:
        """Restart the owned session after all page-dependent read state has been released."""
        ...

    @property
    def page_generation(self) -> int:
        """Identify replaced pages whose source view must be restored before reading."""
        ...

    def evaluate(self, expression: str, *, timeout_ms: float = 15_000) -> JsonValue:
        """Read structured source data within a finite site-owned operation budget."""
        ...

    def scroll(
        self, distance: int, *, selector: str | None = None, timeout_ms: float = 15_000
    ) -> None:
        """Scroll using the active pacing policy, optionally over a scoped element."""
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


class CommittedHistory(Protocol):
    """Expose detached, scoped ancestor reads without publication or transaction ownership."""

    def lookup(
        self, entity: str, target: str, identities: Sequence[str]
    ) -> dict[str, CollectedRecord]:
        """Return only committed records in the requested entity and target."""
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
    tracking: Mapping[tuple[str, str, str], Mapping[str, FeedTracking]]
    history: CommittedHistory | None
    collection_attempt: CollectionAttempt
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

    @property
    def collection_settings(self) -> type[BaseModel]:
        """Declare the site's validated collection settings."""
        ...

    def canonical_target(self, target: str) -> str:
        """Validate and normalize a configured target without browser access."""
        ...

    def validate_entity(self, entity: Entity, identities: IdentityResolution) -> None:
        """Check source-specific schema and identity requirements before browsing."""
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
        self, target: str, entity: Entity, settings: JsonObject, context: StepContext
    ) -> TargetCollection:
        """Return one complete target read with verified source coverage."""
        ...


class Provider(ModelExecutor, Protocol):
    """Registered model backend implementing AUDRE's contracts."""

    def capabilities(self, model: str) -> ModelCapabilities:
        """Resolve supported features for this specific model."""
        ...
