"""Enforce source windows, observable traversal progress, and retry-stable deadlines."""

from __future__ import annotations

from collections.abc import Generator

from collections.abc import Callable, Sequence
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
import math
from time import monotonic
from typing import Literal

from pydantic import AwareDatetime

from audre.domain.contracts import Contract, JsonObject, Nonempty
from audre.domain.errors import AudreError
from audre.domain.retrieval import (
    ActivityCompletion,
    CollectionScope,
    FeedCompletion,
    FeedObservation,
    FeedTracking,
    RetrievalSettings,
    TargetCollection,
)


class FeedEntry(Contract):
    """Describe a source placement using explicit timestamp and placement evidence."""

    source_identity: Nonempty
    created_at: AwareDatetime | None = None
    placement: Literal["chronological", "pinned", "non_feed"] = "chronological"


class SourceWindow:
    """Freeze an inclusive source interval independently of later wall-clock movement."""

    def __init__(
        self,
        run_start: datetime,
        settings: RetrievalSettings,
        tracking: FeedTracking,
    ) -> None:
        if run_start.tzinfo is None or run_start.utcoffset() is None:
            raise ValueError("Run boundary requires a timezone")
        self.run_start: datetime = run_start.astimezone(UTC)
        self.backstop: datetime = self.run_start - timedelta(days=settings.historical_backstop_days)
        if tracking.last_completed_run is not None and tracking.last_completed_run > self.run_start:
            raise AudreError("Committed feed coverage is newer than the attempt boundary")
        self.cutoff: datetime = self.backstop
        if tracking.last_completed_run is not None:
            self.cutoff = max(
                self.backstop,
                tracking.last_completed_run - timedelta(hours=settings.timestamp_overlap_hours),
            )
        self.initial: bool = tracking.last_completed_run is None
        self.coverage_gap: tuple[datetime, datetime] | None = (
            (tracking.last_completed_run, self.backstop)
            if tracking.last_completed_run is not None
            and tracking.last_completed_run < self.backstop
            else None
        )

    def contains(self, instant: datetime) -> bool:
        """Include both timestamp ties and the fixed upper boundary."""
        return self.cutoff <= instant <= self.run_start


class ChronologicalTraversal:
    """Validate every loaded batch before accepting a chronological completion boundary."""

    STRICT_ORDER: timedelta = timedelta(0)

    def __init__(
        self,
        pass_name: Literal["posts", "comments"],
        window: SourceWindow,
        *,
        max_reversal: timedelta = STRICT_ORDER,
    ) -> None:
        """Allow a bounded rise from the oldest timestamp and read that far past the cutoff."""
        if max_reversal < self.STRICT_ORDER:
            raise ValueError("Maximum feed reversal must be nonnegative")
        self.max_reversal: timedelta = max_reversal
        self.pass_name: Literal["posts", "comments"] = pass_name
        self.window: SourceWindow = window
        self.observations: dict[str, FeedObservation] = {}
        self.seen: dict[str, datetime] = {}
        self.ordered: set[str] = set()
        self.oldest: datetime | None = None
        self.reason: Literal["cutoff_reached", "feed_exhausted"] | None = None

    def _advance(
        self, oldest: datetime | None, instant: datetime, *, within_batch: bool = False
    ) -> datetime:
        """Keep the minimum so successive reversals cannot accumulate."""
        if oldest is None or instant <= oldest:
            return instant
        if instant - oldest > self.max_reversal:
            location = " within loaded batch" if within_batch else ""
            raise AudreError(
                f"Chronological feed ordering violation{location}: "
                + f"reversal of {instant - oldest} exceeds {self.max_reversal}"
            )
        return oldest

    def observe(
        self,
        entries: Sequence[FeedEntry],
        *,
        mode_verified: bool,
        settled: bool = True,
        exhausted: bool = False,
        truncated: bool = False,
    ) -> list[FeedObservation]:
        """Return newly eligible feed items without inferring completion from an empty batch.

        :param exhausted: Positive adapter evidence of true source exhaustion.
        :param truncated: Positive evidence that the interface truncated its listing.
        :raises AudreError: For mode loss, missing dates, contradictory order or truncation.
        """
        if self.reason is not None:
            raise AudreError("Chronological traversal is already complete")
        if not mode_verified:
            raise AudreError("Required chronological feed mode is unverified")
        if exhausted and (not settled or truncated):
            raise AudreError("Contradictory feed exhaustion evidence")
        seen, ordered = dict(self.seen), set(self.ordered)
        oldest = self.oldest
        batch_oldest: datetime | None = None
        additions: dict[str, FeedObservation] = {}
        for entry in entries:
            if entry.placement == "non_feed":
                continue
            instant = entry.created_at
            if instant is None:
                raise AudreError("Feed item lacks an exact source creation timestamp")
            identity = entry.source_identity
            if identity in seen and seen[identity] != instant:
                raise AudreError("Feed source identity has contradictory creation timestamps")
            seen[identity] = instant
            if entry.placement == "chronological" and instant <= self.window.run_start:
                batch_oldest = self._advance(batch_oldest, instant, within_batch=True)
                if identity not in ordered:
                    oldest = self._advance(oldest, instant)
                    ordered.add(identity)
            if self.window.contains(instant) and identity not in self.observations:
                additions[identity] = FeedObservation(source_identity=identity, created_at=instant)
        past_cutoff = oldest is not None and self.window.cutoff - oldest > self.max_reversal
        if truncated and not past_cutoff:
            raise AudreError("Feed truncated before reaching the source cutoff")
        self.seen, self.ordered = seen, ordered
        self.oldest = oldest
        self.observations.update(additions)
        if settled and past_cutoff:
            self.reason = "cutoff_reached"
        elif exhausted:
            self.reason = "feed_exhausted"
        return list(additions.values())

    def completion(self) -> FeedCompletion:
        """Produce feed-only evidence after verified completion, never from context records."""
        if self.reason is None:
            raise AudreError("Chronological feed retrieval remains incomplete")
        return FeedCompletion(
            pass_name=self.pass_name,
            cutoff=self.window.cutoff,
            reason=self.reason,
            boundary_timestamp=self.oldest if self.reason == "cutoff_reached" else None,
            observations=list(self.observations.values()),
        )


class ActivityTraversal:
    """Stop an activity refresh sample at its first older post, count cap or verified end."""

    def __init__(self, window: SourceWindow, limit: int) -> None:
        if limit < 1:
            raise ValueError("Activity post limit must be positive")
        self.window: SourceWindow = window
        self.limit: int = limit
        self.observations: dict[str, FeedObservation] = {}
        self.seen: dict[str, datetime] = {}
        self.reason: (
            Literal["activity_count_reached", "window_reached", "feed_exhausted"] | None
        ) = None
        self.boundary: datetime | None = None

    def observe(self, entries: Sequence[FeedEntry], *, exhausted: bool = False) -> None:
        """Apply the post-age stop without treating activity order as chronological coverage."""
        if self.reason is not None:
            raise AudreError("Activity refresh sample is already complete")
        for entry in entries:
            if entry.placement == "non_feed":
                continue
            instant = entry.created_at
            if instant is None:
                raise AudreError("Activity post lacks an exact source creation timestamp")
            identifier = entry.source_identity
            if identifier in self.seen and self.seen[identifier] != instant:
                raise AudreError("Activity post has contradictory creation timestamps")
            self.seen[identifier] = instant
            if instant > self.window.run_start:
                continue
            if instant < self.window.cutoff:
                self.reason = "window_reached"
                self.boundary = instant
                break
            self.observations.setdefault(
                identifier, FeedObservation(source_identity=identifier, created_at=instant)
            )
            if len(self.observations) == self.limit:
                self.reason = "activity_count_reached"
                break
        if self.reason is None and exhausted:
            self.reason = "feed_exhausted"

    def completion(self) -> ActivityCompletion:
        """Expose only eligible discussion IDs and the observed sample-ending evidence."""
        if self.reason is None:
            raise AudreError("Activity refresh sample remains incomplete")
        return ActivityCompletion(
            requested_posts=self.limit,
            cutoff=self.window.cutoff,
            reason=self.reason,
            boundary_timestamp=self.boundary,
            source_identities=list(self.observations),
        )


class TraversalProgress:
    """Measure source evidence rather than DOM size or the number of actions attempted."""

    stall_limit: int = 3

    def __init__(self) -> None:
        self.identities: set[str] = set()
        self.content_revisions: set[str] = set()
        self.completed_controls: set[str] = set()
        self.cursors: set[str] = set()
        self.cursor: str | None = None
        self.stalled: int = 0

    def loaded(
        self,
        identities: Sequence[str],
        *,
        cursor: str | None = None,
        completed_controls: Sequence[str] = (),
        content_revisions: Sequence[str] = (),
        completed_load: bool = True,
    ) -> bool:
        """Inspect one settled load attempt; callers must wait for loading to finish first.

        Control tokens must identify positively exhausted work, and revision tokens
        must derive from observed source changes rather than clocks or action counts.
        Positioning within already loaded content is not a completed load attempt.
        :raises AudreError: On a pagination loop or three consecutive stalled loads.
        """
        if cursor is not None and cursor != self.cursor and cursor in self.cursors:
            raise AudreError("Traversal returned to a previously visited pagination cursor")
        new_ids = set(identities) - self.identities
        new_controls = set(completed_controls) - self.completed_controls
        new_revisions = set(content_revisions) - self.content_revisions
        new_cursor = cursor is not None and cursor not in self.cursors
        progressed = bool(new_ids or new_controls or new_revisions or new_cursor)
        self.identities.update(new_ids)
        self.completed_controls.update(new_controls)
        self.content_revisions.update(new_revisions)
        if cursor is not None:
            self.cursors.add(cursor)
            self.cursor = cursor
        self.stalled = 0 if progressed else self.stalled + int(completed_load)
        if self.stalled >= self.stall_limit:
            raise AudreError(
                "Traversal stalled after three completed loads without source progress"
            )
        return progressed


class TargetDeadline:
    """Charge active collection and ordinary retries across both required passes."""

    def __init__(self, seconds: float, clock: Callable[[], float] = monotonic) -> None:
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Collection timeout must be positive and finite")
        self.seconds: float = seconds
        self.clock: Callable[[], float] = clock
        self.started: float = clock()
        self.excluded: float = 0.0
        self.pause_started: float | None = None
        self.pause_depth: int = 0
        self.login_active: bool = False
        self.read_retries: int = 0
        self.browser_restarts: int = 0

    @property
    def elapsed(self) -> float:
        """Exclude trusted human handoffs and site cooldowns, including an active pause."""
        now = self.clock() if self.pause_started is None else self.pause_started
        return max(0.0, now - self.started - self.excluded)

    def check(self) -> None:
        """Fail incomplete retrieval when the target budget is exhausted."""
        if self.elapsed >= self.seconds:
            raise AudreError("Target collection deadline exhausted; retrieval is incomplete")

    def timeout_ms(self, maximum_ms: float = 15_000) -> float:
        """Limit a browser readiness wait to the remaining target budget."""
        if not math.isfinite(maximum_ms) or maximum_ms <= 0:
            raise ValueError("Browser readiness timeout must be positive and finite")
        remaining = self.seconds - self.elapsed
        if remaining <= 0:
            raise AudreError("Target collection deadline exhausted; retrieval is incomplete")
        return min(maximum_ms, remaining * 1000)

    @contextmanager
    def interactive_login(self) -> Generator[None]:
        """Exclude a deliberate human login handoff without forgiving an expired budget."""
        if self.login_active:
            raise AudreError("Target login deadline exclusion is already active")
        self.login_active = True
        try:
            with self.pause():
                yield
        finally:
            self.login_active = False

    @contextmanager
    def pause(self) -> Generator[None]:
        """Suspend a clock at an explicit trusted runner/browser boundary."""
        self.check()
        if self.pause_depth == 0:
            self.pause_started = self.clock()
        self.pause_depth += 1
        try:
            yield
        finally:
            self.pause_depth -= 1
            if self.pause_depth == 0 and self.pause_started is not None:
                self.excluded += self.clock() - self.pause_started
                self.pause_started = None


class CollectionAttempt:
    """Own the fixed source boundary and persistent target clocks across safe replays."""

    def __init__(self, run_start: datetime, clock: Callable[[], float] = monotonic) -> None:
        if run_start.tzinfo is None or run_start.utcoffset() is None:
            raise ValueError("Attempt boundary requires a timezone")
        self.run_start: datetime = run_start.astimezone(UTC).replace(microsecond=0)
        self.clock: Callable[[], float] = clock
        self.deadlines: dict[tuple[str, str, str], TargetDeadline] = {}
        self.receipts: dict[tuple[str, str, str], TargetCollection] = {}
        self.policies: dict[tuple[str, str, str], JsonObject] = {}
        self.cooldown_pauses: dict[str, ExitStack] = {}

    @contextmanager
    def site_cooldown(self, site: str) -> Generator[None]:
        """Exclude only a browser-verified site traffic pause from active target clocks."""
        if site in self.cooldown_pauses:
            raise AudreError("Site cooldown exclusion is already active")
        with ExitStack() as pauses:
            self.cooldown_pauses[site] = pauses
            try:
                deadlines = {
                    clock for (_, owner, _), clock in self.deadlines.items() if owner == site
                }
                for deadline in deadlines:
                    pauses.enter_context(deadline.pause())
                yield
            finally:
                del self.cooldown_pauses[site]

    def require_policy(self, entity: str, site: str, target: str, settings: JsonObject) -> None:
        """Reject conflicting target coverage settings across steps, tool calls and replays."""
        key = entity, site, target
        previous = self.policies.get(key)
        if previous is not None and previous != settings:
            raise AudreError("Target collection policy changed within one attempt")
        self.policies[key] = dict(settings)

    def begin_replay(self) -> None:
        """Discard staged source results on retry while preserving windows and charged time."""
        self.receipts.clear()

    def collected(self, entity: str, site: str, requested: str) -> TargetCollection | None:
        """Reuse a completed target read within this replay without exposing its trusted receipt."""
        for (owner, source, canonical), result in self.receipts.items():
            if (owner, source) == (entity, site) and requested in {
                canonical,
                result.completion.requested_target,
            }:
                return result.model_copy(deep=True)
        return None

    def remember(self, result: TargetCollection) -> None:
        """Retain validated source evidence separately from downstream step or model outputs."""
        validated = TargetCollection.model_validate(result.model_dump())
        completion = validated.completion
        scope = completion.scope
        if completion.run_start != self.run_start:
            raise AudreError("Collected target belongs to a different source window")
        key = scope.entity, scope.site, scope.target
        if key in self.receipts:
            raise AudreError("Collection target was already completed in this replay")
        self.receipts[key] = validated

    def target(self, scope: CollectionScope, seconds: float) -> TargetDeadline:
        """Return the same clock on retry; unrelated target identities get independent clocks."""
        key = scope.entity, scope.site, scope.target
        deadline = self.deadlines.get(key)
        if deadline is None:
            deadline = TargetDeadline(seconds, self.clock)
            self.deadlines[key] = deadline
            if scope.site in self.cooldown_pauses:
                self.cooldown_pauses[scope.site].enter_context(deadline.pause())
        elif deadline.seconds != seconds:
            raise AudreError("Target collection timeout changed within one attempt")
        deadline.check()
        return deadline

    def resolve_target(
        self, requested: CollectionScope, canonical: CollectionScope
    ) -> TargetDeadline:
        """Bind a source-confirmed alias to the same budget without forgiving discovery time."""
        if (requested.entity, requested.site) != (canonical.entity, canonical.site):
            raise AudreError("Target resolution cannot change entity or site")
        before = requested.entity, requested.site, requested.target
        after = canonical.entity, canonical.site, canonical.target
        if before not in self.deadlines:
            raise AudreError("Target resolution requires an active collection budget")
        previous = self.deadlines[before]
        existing = self.deadlines.get(after, previous)
        if previous.seconds != existing.seconds:
            raise AudreError("Resolved target collection budgets disagree")
        deadline = max((previous, existing), key=lambda item: item.elapsed)
        if previous is not existing:
            deadline.read_retries = previous.read_retries + existing.read_retries
            deadline.browser_restarts = previous.browser_restarts + existing.browser_restarts
        for key, candidate in list(self.deadlines.items()):
            if candidate is previous or candidate is existing:
                self.deadlines[key] = deadline
        self.deadlines[after] = deadline
        deadline.check()
        return deadline
