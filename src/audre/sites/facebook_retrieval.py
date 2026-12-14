"""Collect Facebook New Posts and Recent Activity as one temporary discussion-complete operation."""

from __future__ import annotations

from audre.sites.traversal import TargetDeadline

from collections.abc import Callable

from audre.diagnostics.progress import CollectionProgress

from datetime import UTC, datetime, timedelta

from audre.domain.contracts import Event, JsonObject
from audre.domain.retrieval import (
    ActivityCompletion,
    CollectionCompletion,
    CollectionScope,
    FacebookRetrievalSettings,
    FeedCompletion,
    FeedObservation,
    FeedTracking,
    IndividualExclusion,
    TargetCollection,
)
from audre.sites.collection import SourceReference
from audre.sites.discussion import DiscussionResult, DiscussionTraversal, IndividualUnavailable
from audre.sites.facebook_data import FacebookTarget
from audre.sites.facebook_metadata import FacebookMetadata
from audre.sites.facebook_discussion import FacebookDiscussion
from audre.sites.facebook_feed_browser import FacebookFeedBrowser
from audre.sites.login import FormLoginSite
from audre.sites.retrieval import SourceAccumulator, TargetReadContext
from audre.sites.recovery import ReadRecovery
from audre.domain.interfaces import CollectionBrowserOperations
from audre.sites.traversal import (
    ActivityTraversal,
    ChronologicalTraversal,
    SourceWindow,
    TraversalProgress,
)


class FacebookRetrieval:
    """Retain both pass results until the runner can publish the complete target atomically."""

    MAX_POST_REVERSAL: timedelta = timedelta(seconds=3)

    def __init__(
        self,
        site: FormLoginSite,
        target: str,
        settings: FacebookRetrievalSettings,
        context: TargetReadContext,
    ) -> None:
        self.site: FormLoginSite = site
        self.requested_target: str = target
        self.target: FacebookTarget = FacebookTarget(target)
        self.settings: FacebookRetrievalSettings = settings
        self.context: TargetReadContext = context
        self.browser: CollectionBrowserOperations = context.browser
        self.scope: CollectionScope = CollectionScope(
            entity=context.entity.name, site="facebook", target=self.target.url
        )
        self.deadline: TargetDeadline = context.attempt.target(
            self.scope, settings.collection_timeout_seconds
        )
        self.accumulator: SourceAccumulator = SourceAccumulator(context, self.target.url)
        self.expanded: dict[str, JsonObject] = {}
        self.unavailable: dict[str, IndividualUnavailable] = {}
        self.expansions: int = 0
        self.reused: int = 0
        self.progress: CollectionProgress = CollectionProgress(context.emit, self.scope)
        self.active_pass: str = "preflight"
        self.feed_batches: int = 0
        self.context_fetches: int = 0

    def check(self) -> None:
        """Retain cancellation, ownership and the target clock across both feed and discussion reads."""
        self.context.check()
        self.deadline.check()
        self.progress.observe(self.accumulator.progress_counts())

    def recover[T](self, source_id: str, operation: Callable[[], T]) -> T:
        """Rebuild an incomplete source read under the target's shared recovery policy."""
        return ReadRecovery(
            self.browser,
            self.deadline,
            self.check,
            self.context.emit,
            site="facebook",
            target=self.target.url,
            source_id=source_id,
        ).run(lambda page: operation())

    def event(
        self, operation: str, message: str, details: JsonObject, *, warning: bool = False
    ) -> None:
        """Keep completion diagnostics scoped and free of content and pagination tokens."""
        if operation == "collection.pass.started":
            self.progress.scope = self.scope
            self.progress.start(str(details["pass"]))
        elif operation == "collection.pass.completed":
            self.progress.observe(self.accumulator.progress_counts(), final=True)
        self.context.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="warning" if warning else "info",
                operation=operation,
                message=message,
                site="facebook",
                entities=[self.scope.entity],
                details={"target": self.target.url, **details},
            )
        )

    def feed(self) -> FacebookFeedBrowser:
        """Create a short capture lifetime that never accumulates unrelated discussion responses."""
        return FacebookFeedBrowser(self.browser, self.site, self.target, self.deadline, self.check)

    def preflight(self) -> None:
        """Verify both required source modes and reconcile any source-confirmed group alias."""
        with self.feed() as feed:
            feed.open("CHRONOLOGICAL")
            self.check()
            feed.open("RECENT_ACTIVITY")
        scope = CollectionScope(entity=self.scope.entity, site="facebook", target=self.target.url)
        self.deadline = self.context.attempt.resolve_target(self.scope, scope)
        self.scope = scope
        self.accumulator = SourceAccumulator(self.context, self.target.url)

    def needs_refresh(self, identifier: str, signals: JsonObject) -> bool:
        """Reuse completed overlap unless newly observed content or comments require another read."""
        previous = self.expanded.get(identifier)
        if previous is None:
            return True
        if (
            "content" in signals
            and "content" in previous
            and signals["content"] != previous["content"]
        ):
            return True
        count = signals.get("comment_count")
        if isinstance(count, int) and not isinstance(count, bool):
            earlier = previous.get("comment_count")
            if isinstance(earlier, int) and count != earlier:
                return True
            if earlier is None:
                observed = sum(
                    item.root is not None and item.root.id == identifier
                    for item in self.accumulator.items.values()
                )
                if count > observed:
                    return True
        comments = signals.get("comment_ids")
        return isinstance(comments, list) and any(
            isinstance(value, str) and ("comment", value) not in self.accumulator.items
            for value in comments
        )

    def discussion(self, identifier: str, signals: JsonObject) -> bool:
        """Read all accessible discussion content or retain a confirmed individual exclusion."""
        self.check()
        if identifier in self.unavailable:
            return False
        if not self.needs_refresh(identifier, signals):
            self.reused += 1
            return True
        try:
            result = ReadRecovery(
                self.browser,
                self.deadline,
                self.check,
                self.context.emit,
                site="facebook",
                target=self.target.url,
                source_id=identifier,
            ).run(lambda browser: self.read_discussion(identifier, browser))
        except IndividualUnavailable as exc:
            retained = identifier in self.expanded
            if not retained:
                self.unavailable[identifier] = exc
            self.event(
                (
                    "collection.discussion.refresh_unavailable"
                    if retained
                    else "collection.individual.unavailable"
                ),
                (
                    "Discussion refresh unavailable; retaining completed observations"
                    if retained
                    else "Source confirmed an unavailable discussion"
                ),
                {
                    "source_id": identifier,
                    "reason": exc.reason,
                    "verified_at": exc.verified_at.isoformat(),
                },
                warning=True,
            )
            return retained
        self.accumulator.add(result.items)
        self.expanded[identifier] = signals
        self.expansions += result.expansions
        return True

    def read_discussion(
        self, identifier: str, browser: CollectionBrowserOperations
    ) -> DiscussionResult:
        """Restart only an incomplete discussion from its verified source document."""
        self.context_fetches += 1
        self.progress.traversal("discussion.expand")
        with FacebookDiscussion(
            browser, self.site, self.target, identifier, self.deadline
        ) as adapter:
            return DiscussionTraversal(adapter, self.deadline, self.check).collect(
                self.target.post_url(identifier)
            )

    def post_window(self) -> SourceWindow:
        """Share one checkpoint-derived post window across both Facebook passes."""
        return SourceWindow(
            self.context.attempt.run_start,
            self.settings,
            self.context.feeds(self.scope).get("posts", FeedTracking()),
        )

    def posts(self) -> FeedCompletion:
        """Select New Posts to the source cutoff, then completely read every selected discussion."""
        self.active_pass = "posts"
        window = self.post_window()
        self.event(
            "collection.pass.started",
            "Required Facebook New Posts read started",
            {
                "pass": "posts",
                "cutoff": window.cutoff.isoformat(),
                "run_start": window.run_start.isoformat(),
                "initial_historical_limit": window.initial,
            },
        )
        if window.coverage_gap is not None:
            start, end = window.coverage_gap
            self.event(
                "collection.coverage.gap",
                "Historical backstop excludes an unverified interval",
                {
                    "pass": "posts",
                    "gap_start": start.isoformat(),
                    "gap_end": end.isoformat(),
                },
                warning=True,
            )
        traversal = ChronologicalTraversal("posts", window, max_reversal=self.MAX_POST_REVERSAL)
        progress = TraversalProgress()
        signals: dict[str, JsonObject] = {}
        with self.feed() as feed:
            batch = feed.open("CHRONOLOGICAL")
            completed_load = True
            while True:
                self.check()
                self.feed_batches += 1
                traversal.observe(batch.entries, mode_verified=True, exhausted=feed.true_end)
                signals.update(batch.signals)
                if traversal.reason is not None:
                    break
                progress.loaded(
                    [entry.source_identity for entry in batch.entries],
                    cursor=batch.cursor,
                    completed_load=completed_load,
                )
                self.progress.traversal("posts.next_page", {"buffered": feed.has_buffered_page})
                completed_load = False if feed.has_buffered_page else feed.advance()
                batch = feed.read()
        completion = traversal.completion()
        observations: list[FeedObservation] = []
        for item in completion.observations:
            if self.discussion(item.source_identity, signals.get(item.source_identity, {})):
                observations.append(
                    FeedObservation(
                        source_identity=self.accumulator.identity(
                            SourceReference(kind="post", id=item.source_identity)
                        ),
                        created_at=item.created_at,
                    )
                )
        completion = completion.model_copy(update={"observations": observations})
        self.event(
            "collection.pass.completed",
            "Facebook New Posts staged for coupled publication",
            {
                "pass": "posts",
                "reason": completion.reason,
                "feed_items": len(observations),
                "cutoff": completion.cutoff.isoformat(),
            },
        )
        return completion

    def activity(self) -> ActivityCompletion:
        """Refresh within the post window until its boundary or distinct-post cap is reached."""
        self.active_pass = "activity"
        limit = self.settings.recent_activity_posts
        window = self.post_window()
        traversal = ActivityTraversal(window, limit)
        self.event(
            "collection.pass.started",
            "Required Facebook Recent Activity read started",
            {
                "pass": "activity",
                "requested_posts": limit,
                "cutoff": window.cutoff.isoformat(),
                "run_start": window.run_start.isoformat(),
                "initial_historical_limit": window.initial,
            },
        )
        selected: dict[str, JsonObject] = {}
        progress = TraversalProgress()
        with self.feed() as feed:
            batch = feed.open("RECENT_ACTIVITY")
            completed_load = True
            while True:
                self.check()
                self.feed_batches += 1
                traversal.observe(batch.entries, exhausted=feed.true_end)
                for identifier in traversal.observations:
                    selected.setdefault(identifier, {}).update(batch.signals.get(identifier, {}))
                if traversal.reason is not None:
                    break
                progress.loaded(
                    [entry.source_identity for entry in batch.entries],
                    cursor=batch.cursor,
                    completed_load=completed_load,
                )
                self.progress.traversal("activity.next_page", {"buffered": feed.has_buffered_page})
                completed_load = False if feed.has_buffered_page else feed.advance()
                batch = feed.read()
        for identifier, signals in selected.items():
            self.discussion(identifier, signals)
        completion = traversal.completion().model_copy(
            update={
                "source_identities": [
                    self.accumulator.identity(SourceReference(kind="post", id=identifier))
                    for identifier in selected
                ]
            },
        )
        self.event(
            "collection.pass.completed",
            "Facebook Recent Activity staged for coupled publication",
            {
                "pass": "activity",
                "reason": completion.reason,
                "selected_posts": len(selected),
                "cutoff": completion.cutoff.isoformat(),
                "boundary_timestamp": (
                    completion.boundary_timestamp.isoformat()
                    if completion.boundary_timestamp is not None
                    else None
                ),
                "reused_discussions": self.reused,
                "individual_exclusions": len(self.unavailable),
                "coverage": "window-bounded activity refresh sample",
            },
        )
        return completion

    def collect(self) -> TargetCollection:
        """Return records and coupled completion evidence only after both required passes succeed."""
        try:
            result = self.collect_passes()
        except (Exception, KeyboardInterrupt) as exc:
            self.context.failed(self.scope, self.active_pass, self.deadline, exc)
            raise
        self.context.staged(
            result,
            self.deadline,
            {
                "duplicates": self.accumulator.duplicates,
                "context_fetches": self.context_fetches,
                "expansion_actions": self.expansions,
                "feed_batches": self.feed_batches,
                "reused_discussions": self.reused,
                "coverage": "window-bounded activity refresh sample",
            },
        )
        return result

    def collect_passes(self) -> TargetCollection:
        """Validate both source modes and accumulate one complete temporary target."""
        self.check()
        self.active_pass = "metadata"
        self.event(
            "collection.pass.started", "Required target metadata read started", {"pass": "metadata"}
        )
        metadata = self.recover(
            "metadata",
            lambda: FacebookMetadata.read(self.browser, self.site, self.target, self.deadline),
        )
        scope = CollectionScope(entity=self.scope.entity, site="facebook", target=self.target.url)
        self.deadline = self.context.attempt.resolve_target(self.scope, scope)
        self.scope = scope
        self.event("collection.pass.completed", "Target metadata validated", {"pass": "metadata"})
        self.active_pass = "preflight"
        self.recover("preflight", self.preflight)
        posts = self.recover("posts", self.posts)
        activity = self.recover("activity", self.activity)
        self.check()
        result = TargetCollection(
            records=self.accumulator.records(),
            completion=CollectionCompletion(
                scope=self.scope,
                requested_target=self.requested_target,
                source_target_id=self.target.identifier,
                run_start=self.context.attempt.run_start,
                metadata=metadata,
                passes=[posts, activity],
                exclusions=[
                    IndividualExclusion(
                        source_identity=self.accumulator.identity(
                            SourceReference(kind="post", id=identifier)
                        ),
                        reason=proof.reason,
                        verified_at=proof.verified_at,
                    )
                    for identifier, proof in self.unavailable.items()
                ],
            ),
        )
        self.check()
        return result
