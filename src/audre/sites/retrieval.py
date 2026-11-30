"""Supply read-only attempt services and deduplicate source observations for coupled retrieval."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from playwright.sync_api import TimeoutError as BrowserTimeout

from audre.domain.contracts import CollectedRecord, Entity, Event, JsonObject
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.interfaces import (
    CollectionBrowserOperations,
    CommittedHistory,
    IdentityResolution,
    StepContext,
)
from audre.domain.retrieval import CollectionScope, FeedCompletion, FeedTracking, TargetCollection
from audre.sites.collection import RecordNormalizer, SourceItem, SourceReference
from audre.sites.traversal import CollectionAttempt, TargetDeadline


@dataclass(kw_only=True)
class TargetReadContext:
    """Bind one target read to the enclosing attempt's fixed boundary and owned capabilities."""

    entity: Entity
    browser: CollectionBrowserOperations
    identities: IdentityResolution
    history: CommittedHistory
    attempt: CollectionAttempt
    tracking: Mapping[tuple[str, str, str], Mapping[str, FeedTracking]]
    check: Callable[[], None]
    emit: Callable[[Event], None]

    @classmethod
    def for_step(cls, entity: Entity, site: str, context: StepContext) -> TargetReadContext:
        """Bind the current worker's read services without granting publication authority."""
        context.check()
        if context.history is None:
            raise ConfigurationError("Discussion collection requires committed history access")
        return cls(
            entity=entity,
            browser=context.browsers[site],
            identities=context.identities,
            history=context.history,
            attempt=context.collection_attempt,
            tracking=context.tracking,
            check=context.check,
            emit=context.diagnostics.emit,
        )

    def feeds(self, scope: CollectionScope) -> Mapping[str, FeedTracking]:
        """Read a pre-browse snapshot; absent coverage is not inferred from stored records."""
        return self.tracking.get((scope.entity, scope.site, scope.target), {})

    def staged(
        self, result: TargetCollection, deadline: TargetDeadline, metrics: JsonObject
    ) -> None:
        """Report complete temporary coverage without claiming that publication has committed."""
        completion = result.completion
        scope = completion.scope
        for evidence in completion.passes:
            details: JsonObject = {
                "target": scope.target,
                "pass": evidence.pass_name,
                "run_start": completion.run_start.isoformat(),
                "commit_outcome": "staged",
                "reason": evidence.reason,
                "elapsed_seconds": deadline.elapsed,
            }
            if isinstance(evidence, FeedCompletion):
                previous = (
                    self.feeds(scope).get(evidence.pass_name, FeedTracking()).newest_timestamp
                )
                newest = evidence.newest_timestamp
                proposed = max(
                    (value for value in (previous, newest) if value is not None), default=None
                )
                details.update(
                    {
                        "cutoff": evidence.cutoff.isoformat(),
                        "previous_checkpoint": previous.isoformat() if previous else None,
                        "proposed_checkpoint": proposed.isoformat() if proposed else None,
                        "feed_items": len(evidence.observations),
                    }
                )
            else:
                details.update(
                    {
                        "requested_posts": evidence.requested_posts,
                        "selected_posts": len(evidence.source_identities),
                    }
                )
            self.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="debug",
                    operation="collection.coverage.staged",
                    message="Coupled source coverage awaits target pipeline validation and publication",
                    site=scope.site,
                    entities=[scope.entity],
                    details=details,
                )
            )
        counts: JsonObject = {
            kind: sum(record.payload.get("kind") == kind for record in result.records)
            for kind in ("post", "comment", "reply")
        }
        self.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="collection.target.staged",
                message="Both required passes completed; records remain temporary",
                site=scope.site,
                entities=[scope.entity],
                details={
                    "target": scope.target,
                    "run_start": completion.run_start.isoformat(),
                    "commit_outcome": "staged",
                    "unique_records": counts,
                    "unavailable_ancestors": sum(
                        record.parent_unavailable_reason is not None for record in result.records
                    ),
                    "individual_exclusions": len(completion.exclusions),
                    "elapsed_seconds": deadline.elapsed,
                    **metrics,
                },
            )
        )

    def failed(
        self, scope: CollectionScope, pass_name: str, deadline: TargetDeadline, error: BaseException
    ) -> None:
        """Retain source scope and incomplete coverage without logging raw browser exceptions."""
        category = (
            error.category
            if isinstance(error, AudreError)
            else (
                ErrorCategory.TRANSIENT
                if isinstance(error, BrowserTimeout)
                else (
                    ErrorCategory.CANCELLATION
                    if isinstance(error, KeyboardInterrupt)
                    else ErrorCategory.HARD
                )
            )
        )
        self.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity=(
                    "warning"
                    if category in {ErrorCategory.AUTHENTICATION, ErrorCategory.TRANSIENT}
                    else "info" if category == ErrorCategory.CANCELLATION else "error"
                ),
                category=category,
                operation="collection.incomplete",
                message="Required coupled source collection is incomplete",
                site=scope.site,
                entities=[scope.entity],
                details={
                    "target": scope.target,
                    "pass": pass_name,
                    "run_start": self.attempt.run_start.isoformat(),
                    "commit_outcome": "not_published",
                    "elapsed_seconds": deadline.elapsed,
                    "failure_type": type(error).__name__,
                    "reason": (
                        str(error)
                        if isinstance(error, AudreError)
                        else "Source operation interrupted or failed"
                    ),
                },
            )
        )


class SourceAccumulator:
    """Merge observations across passes and reuse scoped committed parents where available."""

    def __init__(self, context: TargetReadContext, target: str) -> None:
        self.context = context
        self.target = target
        self.normalizer = RecordNormalizer(context.entity, context.identities)
        self.items: dict[tuple[str, str], SourceItem] = {}
        self.known: dict[tuple[str, str], CollectedRecord] = {}
        self.duplicates = 0
        self.counts: Counter[str] = Counter()

    def add(self, items: Sequence[SourceItem]) -> None:
        """Retain explicit fields while rejecting conflicting source relationships."""
        for item in items:
            previous = self.items.get(item.key)
            if previous is not None:
                self.duplicates += 1
                item = self.normalizer.merge(previous, item)
                self.counts[previous.kind] -= 1
            self.items[item.key] = item
            self.counts[item.kind] += 1

    def progress_counts(self) -> JsonObject:
        """Expose cumulative target counts without scanning or copying source payloads."""
        return {
            "records": len(self.items),
            "posts": self.counts["post"],
            "comments": self.counts["comment"],
            "replies": self.counts["reply"],
            "duplicates": self.duplicates,
        }

    def remove(self, key: tuple[str, str]) -> None:
        """Exclude a source-confirmed unavailable item from both records and observed counts."""
        item = self.items.pop(key, None)
        if item is not None:
            self.counts[item.kind] -= 1

    def identity(self, reference: SourceReference) -> str:
        """Resolve known source payloads or a depth-independent source reference."""
        item = self.items.get(reference.key)
        if item is not None:
            return self.context.identities.resolve(
                self.context.entity,
                self.normalizer.payload(item),
                self.target,
            )
        if reference.key in self.known:
            return self.known[reference.key].source_identity
        return self.normalizer.reference_identity(reference, self.target)

    def committed_identity(self, identity: str) -> CollectedRecord | None:
        """Read one scoped source record and make its ancestry available to normalization."""
        self.context.check()
        records = self.context.history.lookup(self.context.entity.name, self.target, [identity])
        record = records.get(identity)
        if record is None:
            return None
        if (
            record.entity != self.context.entity.name
            or record.target != self.target
            or record.source_identity != identity
        ):
            raise AudreError("Committed history returned an out-of-scope source record")
        identifier, kind = record.payload.get("id"), record.payload.get("kind")
        if (
            not isinstance(identifier, str)
            or not isinstance(kind, str)
            or kind not in {"post", "comment", "reply"}
        ):
            raise AudreError("Committed discussion source identity is not recognized")
        key = "post" if kind == "post" else "comment", identifier
        self.known[key] = record
        return record

    def committed(self, reference: SourceReference) -> CollectedRecord | None:
        """Look up a source identity without retrieving unrelated target history."""
        if reference.key in self.known:
            return self.known[reference.key]
        return self.committed_identity(self.identity(reference))

    def records(self) -> list[CollectedRecord]:
        """Normalize the coupled batch once, with committed ancestry supplied explicitly."""
        return self.normalizer.records(
            list(self.items.values()),
            self.target,
            datetime.now(UTC),
            known_records=self.known,
        )
