"""Manage one bounded background log view through cmd2's public alert interface."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from threading import Event as Signal, RLock, Thread

from cmd2 import Cmd
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.text import Text

from audre.cli.event_output import EventOutput
from audre.config.paths import Setup
from audre.diagnostics.events import EventWriter
from audre.diagnostics.follow import EventFollower
from audre.diagnostics.reader import EventReader
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.service import DiagnosticService
from audre.domain.contracts import JsonObject
from audre.domain.errors import ConfigurationError
from audre.domain.event_queries import LocalEventQuery
from audre.storage.database import Database


class LogResources:
    """Own a viewer's database separately from a short-lived REPL command context."""

    def __init__(self, setup: Setup, redactor: SecretRedactor, request: LocalEventQuery) -> None:
        self.setup: Setup = setup
        self.redactor: SecretRedactor = redactor
        self.database: Database = Database(setup.paths.database_url(setup.settings))
        writer = EventWriter(self.database, redactor, setup.settings.diagnostics.record_level)
        self.follower: EventFollower = EventFollower(
            EventReader(self.database, setup.paths.state_dir),
            request,
            reconcile=DiagnosticService(setup, writer).reconcile,
        )

    def close(self) -> None:
        """Detach and release connections without controlling the selected execution."""
        self.follower.stop()
        self.database.close()


class AlertBatch:
    """Acknowledge one deferred render and suppress it if the viewer is replaced."""

    def __init__(
        self,
        render: Callable[[], RenderableType],
        valid: Callable[[], bool],
        acknowledge: Callable[[], None] | None = None,
    ) -> None:
        self.render: Callable[[], RenderableType] = render
        self.valid: Callable[[], bool] = valid
        self.acknowledge: Callable[[], None] | None = acknowledge
        self.done: Signal = Signal()
        self.accepted: bool = False
        self.failed: bool = False

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Render only while current; never let a renderer exception kill cmd2's alerter."""
        try:
            if self.valid():
                yield self.render()
                if self.acknowledge is not None:
                    self.acknowledge()
                self.accepted = True
        except Exception:
            self.failed = True
            yield Text("Log view display failed; recorded events remain available.")
        finally:
            self.done.set()

    def discard(self) -> None:
        """Wake a waiting worker when its queued frame is no longer current."""
        self.done.set()


@dataclass
class ReplView:
    """Track one viewer generation and at most one pending display batch."""

    resources: LogResources
    output: EventOutput
    cancelled: Signal
    worker: Thread | None = None
    pending: AlertBatch | None = None
    finished: bool = False


class ReplLogController:
    """Replace/refine one viewer while cmd2 remains responsible for the input prompt."""

    mutable: frozenset[str] = frozenset(
        {
            "entities",
            "profiles",
            "plans",
            "steps",
            "sites",
            "operations",
            "categories",
            "outcomes",
            "severity",
        }
    )

    def __init__(self, app: Cmd) -> None:
        self.app: Cmd = app
        self.view: ReplView | None = None
        self.lock: RLock = RLock()
        self.queued: bool = False
        self.pending: AlertBatch | None = None

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Drain one replaceable slot; stale switches never accumulate cmd2 alerts."""
        with self.lock:
            batch = self.pending
            self.pending = None
            try:
                if batch is not None:
                    yield from batch.__rich_console__(console, options)
            finally:
                self.queued = False

    def deliver(self, view: ReplView, batch: AlertBatch) -> None:
        """Enqueue at most one alert, updating its payload during prompt pauses."""
        with self.lock:
            if not self.valid(view):
                batch.discard()
                return
            self.pending = batch
            enqueue = not self.queued
            self.queued = True
        if enqueue:
            self.app.add_alert(msg=self, soft_wrap=False)

    def valid(self, view: ReplView) -> bool:
        """Discard stale generations without accessing cmd2's private queue."""
        with self.lock:
            return self.view is view and not view.cancelled.is_set()

    def candidate(
        self, setup: Setup, redactor: SecretRedactor, request: LocalEventQuery
    ) -> ReplView:
        """Validate and register the new view before touching the active one."""
        resources = LogResources(setup, redactor, request)
        try:
            resources.follower.prepare()
        except BaseException:
            resources.close()
            raise
        return ReplView(
            resources,
            EventOutput(
                self.app.stdout,
                self.app.stdout,
                debug=request.severity == "debug",
                redactor=redactor,
            ),
            Signal(),
        )

    def install(self, view: ReplView) -> ReplView | None:
        """Switch generation atomically; join the old worker only after releasing the lock."""
        old = self.view
        if old is not None:
            self.cancel(old)
        self.view = view
        view.worker = Thread(target=self.consume, args=(view,), daemon=True)
        view.worker.start()
        return old

    def replace(self, setup: Setup, redactor: SecretRedactor, request: LocalEventQuery) -> None:
        """Replace only after preparation succeeds, using the new starting position."""
        candidate = self.candidate(setup, redactor, request)
        with self.lock:
            old = self.install(candidate)
        self.join(old)

    def refine(self, updates: JsonObject, clear: Iterable[str] = ()) -> None:
        """Continue after the last acknowledged position with newly bound filters."""
        clear = set(clear)
        if (set(updates) | clear) - self.mutable or set(updates) & clear:
            raise ConfigurationError("Invalid or conflicting log refinement filters")
        with self.lock:
            old = self.view
            if old is None or old.finished:
                raise ConfigurationError("There is no active log view to refine")
            follower = old.resources.follower
            filters = follower.request.filters() | updates | {name: [] for name in clear}
            request = LocalEventQuery.model_validate(
                filters
                | {
                    "after_event_id": follower.position,
                    "follow": True,
                    "page_size": follower.request.page_size,
                }
            )
            candidate = self.candidate(old.resources.setup, old.resources.redactor, request)
            self.install(candidate)
        self.join(old)

    def consume(self, view: ReplView) -> None:
        """Wait for each rendered batch so inactive prompts leave backlog in the database."""
        follower = view.resources.follower
        message: str | None = None
        try:
            for scan in follower.pages():
                with self.lock:
                    if not self.valid(view):
                        return
                    if not view.output.has_content(scan):
                        follower.acknowledge(scan)
                        continue
                    batch = AlertBatch(
                        lambda scan=scan: view.output.render(scan),
                        lambda: self.valid(view),
                        lambda scan=scan: follower.acknowledge(scan),
                    )
                    view.pending = batch
                self.deliver(view, batch)
                batch.done.wait()
                with self.lock:
                    if not self.valid(view):
                        return
                    if batch.failed:
                        message = "Log view stopped after a display failure."
                        break
                    if batch.accepted:
                        follower.acknowledge(scan)
                    view.pending = None
            if message is None:
                message = f"Log view finished ({follower.reason})."
        except Exception as exc:
            message = f"Log view stopped: {view.resources.redactor.text(str(exc))}"
        finally:
            view.resources.close()
            final_batch = None
            with self.lock:
                view.finished = True
                if self.valid(view) and message is not None:
                    cursor = follower.resume_cursor
                    summary = Group(
                        view.output.renderer.notice(message),
                        (Text(EventOutput.resume_hint(follower.position)) if cursor else Text("")),
                    )
                    view.pending = AlertBatch(lambda: summary, lambda: self.valid(view))
                    final_batch = view.pending
            if final_batch is not None:
                self.deliver(view, final_batch)

    @staticmethod
    def cancel(view: ReplView) -> None:
        """Invalidate pending display before waking its blocked worker."""
        view.cancelled.set()
        view.resources.follower.stop()
        if view.pending is not None:
            view.pending.discard()

    @staticmethod
    def join(view: ReplView | None) -> None:
        """Bound cleanup to transport recovery without holding the controller lock."""
        if view is not None and view.worker is not None:
            view.worker.join(timeout=15)

    def stop(self) -> int | None:
        """Detach the active view and return its last acknowledged local event position."""
        with self.lock:
            view = self.view
            self.view = None
            if view is not None:
                self.cancel(view)
        self.join(view)
        return view.resources.follower.position if view is not None else None
