"""Traverse complete accessible discussion work through a scoped site adapter."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, Protocol, Self

from pydantic import Field, model_validator

from audre.domain.contracts import Contract, Nonempty
from audre.domain.errors import AudreError
from audre.sites.collection import SourceItem
from audre.sites.traversal import TargetDeadline, TraversalProgress


class IndividualUnavailable(AudreError):
    """Report explicit item unavailability separately from a broken required feed or parser."""

    def __init__(self, post_id: str, reason: Literal["deleted", "removed", "unavailable"]) -> None:
        super().__init__("Source explicitly reported this individual discussion unavailable")
        self.post_id: str = post_id
        self.reason: Literal["deleted", "removed", "unavailable"] = reason
        self.verified_at: datetime = datetime.now(UTC)


class DiscussionControl(Contract):
    """Identify one actionable continuation or text expansion within the active discussion."""

    token: Nonempty
    selector: Nonempty


class DiscussionSnapshot(Contract):
    """Carry observable readiness and remaining work, never an inferred comment total."""

    post_id: Nonempty
    inclusive: bool
    settled: bool
    identities: list[str] = Field(default_factory=list)
    content_revisions: list[str] = Field(default_factory=list)
    controls: list[DiscussionControl] = Field(default_factory=list)
    continuations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unambiguous_controls(self) -> Self:
        """Reject selectors whose source tokens cannot distinguish pending work."""
        tokens = [control.token for control in self.controls]
        if len(tokens) != len(set(tokens)):
            raise ValueError("Discussion controls have ambiguous source identities")
        return self


class DiscussionAdapter(Protocol):
    """Keep source-specific readiness, inclusive sorting and scope validation in one owner."""

    post_id: str

    def canonical_url(self, url: str) -> str:
        """Validate the exact community/thread and retain required continuation parameters."""
        ...

    def open(self, url: str) -> None:
        """Navigate through the browser and select a verifiable inclusive comment mode."""
        ...

    def read(self) -> DiscussionSnapshot:
        """Wait for settled source loading, consume bounded captures, and enumerate work."""
        ...

    def expand(self, control: DiscussionControl) -> None:
        """Perform one paced, scoped click, leaving retry policy to the plan executor."""
        ...

    def items(self) -> list[SourceItem]:
        """Normalize all accumulated observations, rejecting unexplained missing context."""
        ...


class DiscussionResult(Contract):
    """Return completed discussion evidence without durable publication authority."""

    items: list[SourceItem]
    pages: int
    expansions: int


class DiscussionTraversal:
    """Drain an iterative queue without imposing successful depth or expansion limits."""

    def __init__(
        self,
        adapter: DiscussionAdapter,
        deadline: TargetDeadline,
        check: Callable[[], None],
    ) -> None:
        self.adapter: DiscussionAdapter = adapter
        self.deadline: TargetDeadline = deadline
        self.check: Callable[[], None] = check
        self.progress: TraversalProgress = TraversalProgress()
        self.expansions: int = 0

    def checkpoint(self) -> None:
        """Check ownership/cancellation and the shared target budget between work units."""
        self.check()
        self.deadline.check()

    def snapshot(self) -> DiscussionSnapshot:
        """Require the expected discussion and settled inclusive traversal on every read."""
        self.checkpoint()
        snapshot = self.adapter.read()
        self.checkpoint()
        if snapshot.post_id != self.adapter.post_id:
            raise AudreError("Discussion traversal left its source post")
        if not snapshot.inclusive:
            raise AudreError("Discussion inclusive comment mode is unverified")
        if not snapshot.settled:
            raise AudreError("Discussion loading has not settled")
        return snapshot

    def collect(self, url: str) -> DiscussionResult:
        """Complete every scoped continuation and reject loops, stalls and partial ancestry."""
        initial = self.adapter.canonical_url(url)
        pending: deque[tuple[str, tuple[str, ...]]] = deque([(initial, ())])
        visited: set[str] = set()
        edges: dict[str, set[str]] = {}
        while pending:
            current, ancestors = pending.popleft()
            if current in visited:
                continue
            self.checkpoint()
            self.adapter.open(current)
            visited.add(current)
            snapshot = self.snapshot()
            self.progress.loaded(
                snapshot.identities,
                cursor=current,
                content_revisions=snapshot.content_revisions,
            )
            continuations: dict[str, None] = dict.fromkeys(snapshot.continuations)
            while snapshot.controls:
                control = snapshot.controls[0]
                self.checkpoint()
                self.adapter.expand(control)
                self.expansions += 1
                snapshot = self.snapshot()
                remaining = {item.token for item in snapshot.controls}
                self.progress.loaded(
                    snapshot.identities,
                    completed_controls=(
                        [f"{current}:{control.token}"] if control.token not in remaining else []
                    ),
                    content_revisions=snapshot.content_revisions,
                )
                continuations.update(dict.fromkeys(snapshot.continuations))
            path = (*ancestors, current)
            for continuation in continuations:
                canonical = self.adapter.canonical_url(continuation)
                if canonical in path:
                    raise AudreError("Discussion continuation cycle")
                reachable = [canonical]
                checked: set[str] = set()
                while reachable:
                    node = reachable.pop()
                    if node == current:
                        raise AudreError("Discussion continuation cycle")
                    if node not in checked:
                        checked.add(node)
                        reachable.extend(edges.get(node, ()))
                edges.setdefault(current, set()).add(canonical)
                if canonical not in visited:
                    pending.append((canonical, path))
        self.checkpoint()
        items = self.adapter.items()
        roots = [item for item in items if item.kind == "post"]
        if len(roots) != 1 or roots[0].id != self.adapter.post_id:
            raise AudreError("Completed discussion lacks its verified source post")
        if any(item.root is not None and item.root.id != self.adapter.post_id for item in items):
            raise AudreError("Completed discussion contains another source post's comments")
        self.checkpoint()
        return DiscussionResult(items=items, pages=len(visited), expansions=self.expansions)
