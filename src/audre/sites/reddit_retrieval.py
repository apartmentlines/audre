"""Collect both required Reddit feeds into one temporary, parent-complete result."""

from __future__ import annotations

from audre.sites.traversal import TargetDeadline

from audre.diagnostics.progress import CollectionProgress

from datetime import UTC, datetime
from copy import deepcopy
from collections.abc import Callable
import json
from typing import Literal

from playwright.sync_api import TimeoutError as BrowserTimeout

from audre.domain.contracts import Event, JsonObject
from audre.domain.errors import AudreError
from audre.domain.interfaces import CollectionBrowserOperations
from audre.domain.retrieval import (
    CollectionCompletion,
    CollectionScope,
    FeedCompletion,
    FeedObservation,
    FeedTracking,
    IndividualExclusion,
    RedditRetrievalSettings,
    TargetCollection,
)
from audre.sites.collection import SourceItem, SourceReference
from audre.sites.discussion import DiscussionResult, DiscussionTraversal, IndividualUnavailable
from audre.sites.login import FormLoginSite
from audre.sites.reddit_data import RedditData, RedditTarget
from audre.sites.reddit_metadata import RedditMetadata
from audre.sites.reddit_discussion import RedditDiscussion
from audre.sites.reddit_feeds import (
    RedditCommentsPage,
    RedditFeedComment,
    RedditFeeds,
    RedditPostsPage,
)
from audre.sites.retrieval import SourceAccumulator, TargetReadContext
from audre.sites.recovery import ReadRecovery
from audre.sites.traversal import ChronologicalTraversal, FeedEntry, SourceWindow, TraversalProgress


class RedditRetrieval:
    """Keep source-specific feed and hierarchy state under shared browser read recovery."""

    def __init__(
        self,
        site: FormLoginSite,
        target: str,
        settings: RedditRetrievalSettings,
        context: TargetReadContext,
    ) -> None:
        self.site: FormLoginSite = site
        self.requested_target: str = target
        self.target: RedditTarget = RedditTarget(target)
        self.context: TargetReadContext = context
        self.browser: CollectionBrowserOperations = context.browser
        self.scope: CollectionScope = CollectionScope(
            entity=context.entity.name, site="reddit", target=self.target.url
        )
        self.deadline: TargetDeadline = context.attempt.target(
            self.scope, settings.collection_timeout_seconds
        )
        self.accumulator: SourceAccumulator = SourceAccumulator(context, self.target.url)
        self.windows: dict[str, SourceWindow] = {
            name: SourceWindow(
                context.attempt.run_start,
                settings,
                context.feeds(self.scope).get(name, FeedTracking()),
            )
            for name in ("posts", "comments")
        }
        self.expanded: dict[str, RedditDiscussion] = {}
        self.context_fetches: int = 0
        self.unavailable: dict[str, IndividualUnavailable] = {}
        self.comment_exclusions: dict[str, IndividualExclusion] = {}
        self.comment_discards: dict[str, IndividualExclusion] = {}
        self.discussion_expansions: int = 0
        self.progress: CollectionProgress = CollectionProgress(context.emit, self.scope)
        self.active_pass: str = "preflight"
        self.feed_batches: int = 0

    def check(self) -> None:
        """Honor cancellation, ownership and the same target budget at every work boundary."""
        self.context.check()
        self.deadline.check()
        self.progress.observe(self.accumulator.progress_counts())

    def recover[T](
        self,
        source_id: str,
        operation: Callable[[], T],
        browser: CollectionBrowserOperations | None = None,
    ) -> T:
        """Retry a reconstructible source read without replaying completed target work."""
        return ReadRecovery(
            browser or self.browser,
            self.deadline,
            self.check,
            self.context.emit,
            site="reddit",
            target=self.target.url,
            source_id=source_id,
        ).run(lambda page: operation())

    def event(
        self, operation: str, message: str, details: JsonObject, *, warning: bool = False
    ) -> None:
        """Emit scoped source evidence without content, cookies or cursor tokens."""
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
                site="reddit",
                entities=[self.scope.entity],
                details={"target": self.target.url, **details},
            )
        )

    def start_pass(self, name: Literal["posts", "comments"]) -> ChronologicalTraversal:
        """Report the historical limit and any excluded interval before traversing the feed."""
        window = self.windows[name]
        self.active_pass = name
        details: JsonObject = {
            "pass": name,
            "cutoff": window.cutoff.isoformat(),
            "run_start": window.run_start.isoformat(),
            "initial_historical_limit": window.initial,
        }
        self.event("collection.pass.started", "Required Reddit feed read started", details)
        if window.coverage_gap is not None:
            start, end = window.coverage_gap
            self.event(
                "collection.coverage.gap",
                "Historical backstop excludes an unverified interval",
                {"pass": name, "gap_start": start.isoformat(), "gap_end": end.isoformat()},
                warning=True,
            )
        return ChronologicalTraversal(name, window)

    def discussion(self, post_id: str) -> bool:
        """Expand an unknown or incomplete discussion once and retain explicit exclusions."""
        self.check()
        if post_id in self.expanded:
            return True
        if post_id in self.unavailable:
            return False
        try:
            adapter, result = self.read_discussion(
                post_id, f"{self.target.url}comments/{post_id[3:]}/"
            )
        except IndividualUnavailable as exc:
            self.unavailable[post_id] = exc
            self.event(
                "collection.individual.unavailable",
                "Source confirmed an unavailable discussion",
                {
                    "source_id": post_id,
                    "reason": exc.reason,
                    "verified_at": exc.verified_at.isoformat(),
                },
                warning=True,
            )
            return False
        self.accumulator.add(result.items)
        self.record_comment_exclusions(adapter)
        self.discussion_expansions += result.expansions
        self.expanded[post_id] = adapter
        return True

    def read_discussion(
        self, post_id: str, url: str, seed: RedditDiscussion | None = None
    ) -> tuple[RedditDiscussion, DiscussionResult]:
        """Rebuild an interrupted thread without discarding completed discussions or feed cursors."""

        def read() -> tuple[RedditDiscussion, DiscussionResult]:
            self.progress.traversal("discussion.expand")
            adapter = RedditDiscussion(self.browser, self.site, self.target, post_id, self.deadline)
            if seed is not None:
                adapter.data = deepcopy(seed.data)
                adapter.continuation_urls = set(seed.continuation_urls)
                adapter.context_urls = {*seed.context_urls, adapter.canonical_url(url)}
            self.context_fetches += 1
            result = DiscussionTraversal(adapter, self.deadline, self.check).collect(url)
            return adapter, result

        return self.recover(post_id, read)

    def comment_context(
        self, comment: RedditFeedComment, post_id: str, observed: datetime
    ) -> SourceItem | None:
        """Resolve a missing feed item through its permalink while retaining verified thread ancestry."""
        adapter, result = self.read_discussion(post_id, comment.url, self.expanded[post_id])
        self.expanded[post_id] = adapter
        self.accumulator.add(result.items)
        self.record_comment_exclusions(adapter)
        self.discussion_expansions += result.expansions
        source = adapter.data.comments.get(comment.id)
        if source is None:
            raise AudreError("Reddit comment permalink did not expose its source context")
        body = comment.body if comment.body is not None else source.body
        if body is None and source.unavailable is not None:
            return None
        if comment.id in adapter.discarded_comments:
            return None
        parent_id = source.parent or (post_id if source.depth == 0 else None)
        if parent_id is None:
            raise AudreError("Reddit comment permalink lacks its immediate parent")
        parent = SourceReference(
            kind="post" if parent_id.startswith("t3_") else "comment", id=parent_id
        )
        item = comment.model_copy(update={"body": body}).source_item(self.target, parent, observed)
        if parent.key in self.accumulator.items or self.accumulator.committed(parent) is not None:
            return item
        proof = self.comment_exclusions.get(self.accumulator.identity(parent))
        if proof is None:
            raise AudreError("Reddit comment permalink has unexplained missing parent context")
        return item.model_copy(
            update={
                "parent_unavailable_reason": proof.reason,
                "parent_verified_at": proof.verified_at,
            }
        )

    def record_comment_exclusions(self, adapter: RedditDiscussion) -> None:
        """Report unavailable bodies and unresolved branches without publishing empty or orphan records."""
        for identifier, missing in adapter.discarded_comments.items():
            reference = SourceReference(kind="comment", id=identifier)
            identity = self.accumulator.identity(reference)
            if identity in self.comment_discards or reference.key in self.accumulator.items:
                continue
            comment = adapter.data.comments[identifier]
            self.comment_discards[identity] = IndividualExclusion(
                source_identity=identity, reason="unresolved_parent", verified_at=datetime.now(UTC)
            )
            self.event(
                "collection.individual.discarded",
                "Discarded comment because its parent could not be resolved",
                {
                    "source_id": identifier,
                    "root_id": comment.post,
                    "parent_id": comment.parent,
                    "missing_ancestor_id": missing,
                    "reason": "unresolved_parent",
                },
                warning=True,
            )
        for comment in adapter.data.comments.values():
            reference = SourceReference(kind="comment", id=comment.id)
            if reference.key in self.accumulator.items:
                self.comment_discards.pop(self.accumulator.identity(reference), None)
        for comment in adapter.data.comments.values():
            if (
                comment.post != adapter.post_id
                or comment.unavailable is None
                or comment.body is not None
            ):
                continue
            self.exclude_comment(comment.id, comment.post, comment.unavailable, datetime.now(UTC))

    def exclude_comment(
        self,
        identifier: str,
        post_id: str,
        reason: Literal["deleted", "removed", "unavailable"],
        verified_at: datetime,
    ) -> None:
        """Record scoped source evidence for an inaccessible individual without inventing a record."""
        identity = self.accumulator.identity(SourceReference(kind="comment", id=identifier))
        self.comment_discards.pop(identity, None)
        if identity in self.comment_exclusions:
            return
        proof = IndividualExclusion(
            source_identity=identity, reason=reason, verified_at=verified_at
        )
        self.comment_exclusions[identity] = proof
        self.event(
            "collection.individual.unavailable",
            "Source confirmed an unavailable comment",
            {
                "source_id": identifier,
                "root_id": post_id,
                "reason": proof.reason,
                "verified_at": proof.verified_at.isoformat(),
            },
            warning=True,
        )

    def unreadable_feed_comment(
        self, comment: RedditFeedComment, post_id: str, observed: datetime
    ) -> None:
        """Recover readable permalink content or require explicit unavailability before exclusion."""
        if self.discussion(post_id):
            item = self.comment_context(comment, post_id, observed)
            if item is not None:
                self.accumulator.add([item])
        else:
            proof = self.unavailable[post_id]
            self.exclude_comment(comment.id, post_id, proof.reason, proof.verified_at)

    def advance_posts(self, feed: RedditFeeds, previous: RedditPostsPage) -> bool:
        """Scroll toward the loader; only arrival at the current bottom is a completed load attempt."""
        self.check()
        distance = feed.browser.evaluate(
            "Math.max(0, document.documentElement.scrollHeight - innerHeight - scrollY)"
        )
        if not isinstance(distance, (int, float)) or isinstance(distance, bool):
            raise AudreError("Reddit feed scroll position is not recognized")
        reached_loader = distance <= 1600
        self.progress.traversal("posts.scroll", {"reached_loader": reached_loader})
        feed.browser.scroll(min(1600, max(600, int(distance))))
        if reached_loader:
            identifiers = [post.id for post in previous.source.posts]
            expression = """() => {
                const ids = [...document.querySelectorAll('shreddit-post')].map(e=>e.id);
                const partial = [...document.querySelectorAll('shreddit-feed faceplate-partial[src]')]
                    .find(e=>e.getAttribute('src').includes('/community-more-posts/new/'));
                return JSON.stringify(ids) !== IDS || (partial?.getAttribute('src') ?? null) !== CURSOR;
            }""".replace("IDS", json.dumps(json.dumps(identifiers, separators=(",", ":")))).replace(
                "CURSOR", json.dumps(previous.continuation)
            )
            try:
                feed.browser.wait_until(expression, timeout_ms=self.deadline.timeout_ms(4000))
            except BrowserTimeout:
                self.check()
        return reached_loader

    def posts(self, feed: RedditFeeds, page: RedditPostsPage) -> FeedCompletion:
        """Traverse every eligible New post, then complete any truncated post text in its discussion."""
        traversal = self.start_pass("posts")
        progress = TraversalProgress()
        data = RedditData(self.target)
        pending_text: set[str] = set()
        completed_load = True
        while True:
            self.check()
            feed.ready("posts")
            data.consume(page.source.model_dump(mode="json"))
            entries = [
                FeedEntry(
                    source_identity=post.id,
                    created_at=data.timestamp(post.posted),
                    placement=page.placements.get(post.id, "non_feed"),
                )
                for post in page.source.posts
                if post.subreddit.lower() == f"r/{self.target.name}"
            ]
            self.feed_batches += 1
            traversal.observe(entries, mode_verified=True, exhausted=page.empty)
            observed = datetime.now(UTC)
            self.accumulator.add(
                [
                    data.post_item(entry.source_identity).model_copy(
                        update={"observed_at": observed}
                    )
                    for entry in entries
                    if entry.source_identity in traversal.observations
                ]
            )
            pending_text.update(
                control.token.split(":", 1)[0]
                for control in page.controls
                if control.token.split(":", 1)[0] in traversal.observations
            )
            pending_text.update(
                post.id
                for post in page.source.posts
                if post.id in traversal.observations and post.body is None
            )
            if traversal.reason is not None:
                break
            progress.loaded(
                [entry.source_identity for entry in entries],
                cursor=page.cursor,
                completed_load=completed_load,
            )
            completed_load = self.advance_posts(feed, page)
            page = feed.posts()
        for post_id in sorted(pending_text):
            if not self.discussion(post_id):
                self.accumulator.remove(("post", post_id))
                traversal.observations.pop(post_id, None)
        return self.completion(traversal)

    def stored_parent(
        self, comment: RedditFeedComment, root: SourceReference
    ) -> SourceReference | None:
        """Use verified committed parent records without fetching them only for batch membership."""
        accumulator = self.accumulator
        stored = accumulator.committed(SourceReference(kind="comment", id=comment.id))
        if stored is None:
            if comment.parent is None:
                return None
            reference = SourceReference(
                kind="post" if comment.parent.startswith("t3_") else "comment", id=comment.parent
            )
            if reference.key in accumulator.items or accumulator.committed(reference) is not None:
                return reference
            return None
        if stored.source_root_identity != accumulator.identity(root):
            raise AudreError("Reddit feed comment contradicts committed root context")
        if stored.source_parent_identity is None:
            raise AudreError("Committed Reddit comment lacks its immediate parent")
        parent = accumulator.committed_identity(stored.source_parent_identity)
        if parent is None:
            return None
        identifier, kind = parent.payload["id"], parent.payload["kind"]
        if not isinstance(identifier, str) or kind not in {"post", "comment", "reply"}:
            raise AudreError("Committed Reddit parent source is not recognized")
        return SourceReference(kind="post" if kind == "post" else "comment", id=identifier)

    def comment(self, comment: RedditFeedComment, observed: datetime) -> None:
        """Collect one feed item after proving its root and immediate parent independently."""
        self.check()
        post_id = self.target.post_id(comment.url)
        if post_id is None:
            raise AudreError("Reddit feed comment has no scoped root")
        if comment.body is None:
            self.unreadable_feed_comment(comment, post_id, observed)
            return
        root = SourceReference(kind="post", id=post_id)
        accumulator = self.accumulator
        root_available = root.key in accumulator.items or accumulator.committed(root) is not None
        if not root_available:
            self.discussion(post_id)
        item = accumulator.items.get(("comment", comment.id))
        parent = item.parent if item is not None else self.stored_parent(comment, root)
        if parent is None and post_id not in self.unavailable:
            self.discussion(post_id)
            item = accumulator.items.get(("comment", comment.id))
            parent = item.parent if item is not None else None
        if parent is None and post_id not in self.unavailable:
            context = self.comment_context(comment, post_id, observed)
            if context is not None:
                accumulator.add([context])
            return
        if parent is None:
            unavailable = self.unavailable.get(post_id)
            if unavailable is None or comment.parent != post_id:
                raise AudreError("Reddit feed comment has unexplained missing parent context")
            parent = root
            item = comment.source_item(self.target, parent, observed).model_copy(
                update={
                    "parent_unavailable_reason": unavailable.reason,
                    "parent_verified_at": unavailable.verified_at,
                }
            )
            accumulator.add([item])
            return
        feed_item = comment.source_item(self.target, parent, observed)
        if item is None:
            stored = accumulator.known.get(feed_item.key)
            if stored is not None and stored.source_posted_at is not None:
                feed_time = feed_item.posted_at
                if feed_time != stored.source_posted_at.replace(microsecond=0):
                    raise AudreError("Reddit feed timestamp contradicts committed source time")
                feed_item = feed_item.model_copy(
                    update={
                        "posted_at": stored.source_posted_at,
                        "posted_precision": "exact",
                    }
                )
        accumulator.add([feed_item])

    def comments(self, feed: RedditFeeds, page: RedditCommentsPage) -> FeedCompletion:
        """Preserve unread page entries and validated cursors across full-discussion navigation."""
        traversal = self.start_pass("comments")
        progress = TraversalProgress()
        saved = feed.comments_url()
        while True:
            self.check()
            self.recover("comments", lambda: feed.ready("comments"), feed.browser)
            observed = datetime.now(UTC)
            self.feed_batches += 1
            eligible = traversal.observe(
                [
                    FeedEntry(source_identity=item.id, created_at=RedditData.timestamp(item.posted))
                    for item in page.comments
                ],
                mode_verified=True,
                exhausted=page.exhausted,
            )
            selected = {item.source_identity for item in eligible}
            for item in page.comments:
                if item.id not in selected:
                    continue
                self.comment(item, observed)
                self.recover("comments", feed.comments, feed.browser)
            if traversal.reason is not None:
                break
            progress.loaded([item.id for item in page.comments], cursor=saved)
            if not page.next_urls:
                raise AudreError(
                    "Reddit comments feed ended without a verified cutoff or true exhaustion"
                )
            saved = feed.comments_url(page.next_urls[0])
            self.progress.traversal("comments.next_page")
            page = self.recover("comments", lambda: feed.open_comments(saved), feed.browser)
        if traversal.reason == "feed_exhausted" and page.comments:
            self.event(
                "collection.feed.exhausted",
                "Reddit comments listing ended before the cutoff; older discussion comments may exist",
                {
                    "pass": "comments",
                    "cutoff": traversal.window.cutoff.isoformat(),
                    "oldest_available": traversal.oldest.isoformat() if traversal.oldest else None,
                },
                warning=True,
            )
        return self.completion(traversal)

    def completion(self, traversal: ChronologicalTraversal) -> FeedCompletion:
        """Translate source IDs to entity identities, retaining feed precision and source-only coverage."""
        completion = traversal.completion()
        observations: list[FeedObservation] = []
        kind = "post" if completion.pass_name == "posts" else "comment"
        for entry in completion.observations:
            reference = SourceReference(kind=kind, id=entry.source_identity)
            item = self.accumulator.items.get(reference.key)
            if item is None:
                identity = self.accumulator.identity(reference)
                if identity in self.comment_exclusions or identity in self.comment_discards:
                    continue
                raise AudreError("Feed observation lacks a collected record or verified exclusion")
            if item.posted_at is not None and item.posted_at > traversal.window.run_start:
                continue
            observations.append(
                FeedObservation(
                    source_identity=self.accumulator.identity(reference),
                    created_at=entry.created_at,
                    precision="second" if kind == "comment" else "exact",
                )
            )
        completion = completion.model_copy(update={"observations": observations})
        self.event(
            "collection.pass.completed",
            "Required Reddit feed read staged for coupled publication",
            {
                "pass": completion.pass_name,
                "reason": completion.reason,
                "feed_items": len(observations),
                "cutoff": completion.cutoff.isoformat(),
            },
        )
        return completion

    def collect(self) -> TargetCollection:
        """Return a publishable target only after both mandatory feeds and hierarchy validation succeed."""
        try:
            with self.browser.new_page() as post_page, self.browser.new_page() as comment_page:
                result = self.collect_passes(
                    RedditFeeds(post_page, self.site, self.target, self.deadline),
                    RedditFeeds(comment_page, self.site, self.target, self.deadline),
                )
        except (Exception, KeyboardInterrupt) as exc:
            self.context.failed(self.scope, self.active_pass, self.deadline, exc)
            raise
        self.context.staged(
            result,
            self.deadline,
            {
                "duplicates": self.accumulator.duplicates,
                "context_fetches": self.context_fetches,
                "expansion_actions": self.discussion_expansions,
                "feed_batches": self.feed_batches,
            },
        )
        return result

    def collect_passes(self, post_feed: RedditFeeds, comment_feed: RedditFeeds) -> TargetCollection:
        """Validate both source feeds and accumulate one complete temporary target."""
        self.check()
        self.active_pass = "metadata"
        self.event(
            "collection.pass.started", "Required target metadata read started", {"pass": "metadata"}
        )
        metadata = self.recover(
            "metadata", lambda: RedditMetadata.read(self.browser, self.target, self.deadline)
        )
        self.event("collection.pass.completed", "Target metadata validated", {"pass": "metadata"})
        self.active_pass = "preflight"
        initial_posts = self.recover("posts", post_feed.open_posts, post_feed.browser)
        initial_comments = self.recover(
            "comments", comment_feed.open_comments, comment_feed.browser
        )
        pending_posts: RedditPostsPage | None = initial_posts

        def read_posts() -> FeedCompletion:
            nonlocal pending_posts
            page = pending_posts
            pending_posts = None
            return self.posts(post_feed, page if page is not None else post_feed.open_posts())

        posts = self.recover("posts", read_posts, post_feed.browser)
        comments = self.comments(comment_feed, initial_comments)
        self.check()
        result = TargetCollection(
            records=self.accumulator.records(),
            completion=CollectionCompletion(
                scope=self.scope,
                requested_target=self.requested_target,
                source_target_id=self.target.name,
                run_start=self.context.attempt.run_start,
                metadata=metadata,
                passes=[posts, comments],
                exclusions=[
                    *self.comment_exclusions.values(),
                    *self.comment_discards.values(),
                    *[
                        IndividualExclusion(
                            source_identity=self.accumulator.identity(
                                SourceReference(kind="post", id=identifier)
                            ),
                            reason=proof.reason,
                            verified_at=proof.verified_at,
                        )
                        for identifier, proof in self.unavailable.items()
                    ],
                ],
            ),
        )
        self.check()
        return result
