"""Exercise complete discussion work queues with deterministic source adapters."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from audre.domain.errors import AudreError, ErrorCategory
from audre.sites.collection import SourceItem, SourceReference
from audre.sites.discussion import DiscussionControl, DiscussionSnapshot, DiscussionTraversal
from audre.sites.traversal import TargetDeadline
from .test_traversal import MonotonicClock


class DiscussionFixture:
    """Expose settled page states and deterministic expansions while retaining observed IDs."""

    post_id: str = "root"

    def __init__(self, pages: dict[str, list[DiscussionSnapshot]]) -> None:
        self.pages: dict[str, list[DiscussionSnapshot]] = pages
        self.page: str = ""
        self.position: int = 0
        self.opened: list[str] = []
        self.observed: dict[str, None] = {}
        self.on_expand: Callable[[], None] = lambda: None

    def canonical_url(self, url: str) -> str:
        if url not in self.pages:
            raise AudreError("Discussion continuation is outside its target")
        return url

    def open(self, url: str) -> None:
        self.page, self.position = url, 0
        self.opened.append(url)

    def read(self) -> DiscussionSnapshot:
        snapshot = self.pages[self.page][self.position]
        self.observed.update(dict.fromkeys(snapshot.identities))
        return snapshot

    def expand(self, control: DiscussionControl) -> None:
        assert control in self.pages[self.page][self.position].controls
        self.on_expand()
        self.position = min(self.position + 1, len(self.pages[self.page]) - 1)

    def items(self) -> list[SourceItem]:
        root = SourceReference(kind="post", id=self.post_id)
        return [
            SourceItem(
                kind="post" if identity == self.post_id else "comment",
                id=identity,
                parent=None if identity == self.post_id else root,
                root=None if identity == self.post_id else root,
                payload={
                    "id": identity,
                    "kind": "post" if identity == self.post_id else "comment",
                    "content": "Fixture source",
                },
            )
            for identity in self.observed
        ]


def snapshot(
    *identities: str, control: str | None = None, continuations: list[str] | None = None
) -> DiscussionSnapshot:
    """Produce explicit positive readiness evidence and remaining source work."""
    return DiscussionSnapshot(
        post_id="root",
        inclusive=True,
        settled=True,
        identities=["root", *identities],
        controls=[DiscussionControl(token=control, selector=f"#{control}")] if control else [],
        continuations=continuations or [],
    )


def test_discussion_expands_beyond_sample_limits_and_deduplicates_branch_pages() -> None:
    """Every expansion and distinct continuation is processed, including shared branch targets."""
    states = [snapshot(f"c{index}", control=f"expand{index}") for index in range(80)]
    states.append(snapshot("last", continuations=["a", "b"]))
    adapter = DiscussionFixture(
        {"root": states, "a": [snapshot("a", continuations=["b"])], "b": [snapshot("b")]}
    )
    result = DiscussionTraversal(adapter, TargetDeadline(100), lambda: None).collect("root")
    assert result.expansions == 80 and result.pages == 3
    assert len(result.items) == 84
    assert adapter.opened == ["root", "a", "b"]


@pytest.mark.parametrize(
    "field,value,message",
    [
        ("inclusive", False, "inclusive comment mode"),
        ("settled", False, "loading has not settled"),
        ("post_id", "other", "left its source post"),
    ],
)
def test_discussion_revalidates_required_semantics_after_expansion(
    field: str, value: object, message: str
) -> None:
    """A page becoming empty or losing its mode cannot end an incomplete discussion successfully."""
    adapter = DiscussionFixture(
        {"root": [snapshot(control="more"), snapshot().model_copy(update={field: value})]}
    )
    with pytest.raises(AudreError, match=message):
        DiscussionTraversal(adapter, TargetDeadline(100), lambda: None).collect("root")


def test_remaining_control_with_no_progress_fails_after_three_loads() -> None:
    """A control remaining actionable without changed source evidence is never silently skipped."""
    adapter = DiscussionFixture({"root": [snapshot(control="more")]})
    traversal = DiscussionTraversal(adapter, TargetDeadline(100), lambda: None)
    with pytest.raises(AudreError, match="three completed loads"):
        traversal.collect("root")
    assert traversal.expansions == 3


@pytest.mark.parametrize(
    "pages",
    [
        {"root": [snapshot(continuations=["a"])], "a": [snapshot(continuations=["root"])]},
        {
            "root": [snapshot(continuations=["a", "b"])],
            "a": [snapshot(continuations=["b"])],
            "b": [snapshot(continuations=["a"])],
        },
    ],
)
def test_discussion_cycles_are_detected_across_independent_queued_branches(
    pages: dict[str, list[DiscussionSnapshot]],
) -> None:
    """Already visited pages cannot conceal a continuation graph cycle."""
    with pytest.raises(AudreError, match="continuation cycle"):
        DiscussionTraversal(DiscussionFixture(pages), TargetDeadline(100), lambda: None).collect(
            "root"
        )


def test_discussion_rejects_out_of_scope_links_before_following() -> None:
    """Only the active source discussion may contribute queued navigation."""
    adapter = DiscussionFixture({"root": [snapshot(continuations=["foreign"])]})
    with pytest.raises(AudreError, match="outside its target"):
        DiscussionTraversal(adapter, TargetDeadline(100), lambda: None).collect("root")
    assert adapter.opened == ["root"]


def test_discussion_checks_deadline_and_cancellation_between_expansions() -> None:
    """A late interruption prevents the result despite already accumulated records."""
    clock = MonotonicClock()
    adapter = DiscussionFixture(
        {"root": [snapshot(control="first"), snapshot("one", control="second"), snapshot("two")]}
    )
    adapter.on_expand = lambda: clock.advance(60)
    with pytest.raises(AudreError, match="deadline exhausted"):
        DiscussionTraversal(adapter, TargetDeadline(100, clock), lambda: None).collect("root")
    assert "one" in adapter.observed
    cancelled = False

    def cancel() -> None:
        nonlocal cancelled
        cancelled = True

    def check() -> None:
        if cancelled:
            raise AudreError("Collection cancelled", ErrorCategory.CANCELLATION)

    adapter.on_expand = cancel
    with pytest.raises(AudreError, match="cancelled"):
        DiscussionTraversal(adapter, TargetDeadline(100), check).collect("root")
