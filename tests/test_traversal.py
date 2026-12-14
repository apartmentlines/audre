"""Verify chronological completion and recovery budgets without contacting source sites."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from audre.domain.errors import AudreError
from audre.domain.retrieval import CollectionScope, FeedTracking, RetrievalSettings
from audre.sites.traversal import (
    ChronologicalTraversal,
    CollectionAttempt,
    FeedEntry,
    SourceWindow,
    TargetDeadline,
    TraversalProgress,
)

NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)


class MonotonicClock:
    """Advance independently from civil time to exercise wait and login accounting."""

    def __init__(self) -> None:
        self.seconds: float = 100.0

    def __call__(self) -> float:
        return self.seconds

    def advance(self, seconds: float) -> None:
        self.seconds += seconds


def entry(identity: str, age_hours: float) -> FeedEntry:
    """Give a unique source item an exact creation timestamp relative to the run."""
    return FeedEntry(source_identity=identity, created_at=NOW - timedelta(hours=age_hours))


def test_cutoff_backstop_overlap_and_missing_coverage_are_independent() -> None:
    """Recent completion is not inferred from record maxima or an old source timestamp."""
    settings = RetrievalSettings()
    initial = SourceWindow(NOW, settings, FeedTracking())
    assert initial.cutoff == NOW - timedelta(days=3) and initial.initial
    assert initial.coverage_gap is None
    recent = FeedTracking(
        newest_timestamp=NOW - timedelta(days=2),
        last_completed_run=NOW - timedelta(days=1),
        publication_id=1,
    )
    assert SourceWindow(NOW, settings, recent).cutoff == NOW - timedelta(days=2)
    stale = FeedTracking(
        newest_timestamp=NOW - timedelta(days=20),
        last_completed_run=NOW - timedelta(days=10),
        publication_id=1,
    )
    limited = SourceWindow(NOW, settings, stale)
    assert limited.cutoff == initial.cutoff
    assert limited.coverage_gap == (NOW - timedelta(days=10), NOW - timedelta(days=3))
    empty = FeedTracking(last_completed_run=NOW - timedelta(hours=1), publication_id=2)
    empty_window = SourceWindow(NOW, settings, empty)
    assert not empty_window.initial and empty_window.coverage_gap is None
    assert empty_window.cutoff == NOW - timedelta(hours=25)
    with pytest.raises(AudreError, match="newer than"):
        SourceWindow(NOW - timedelta(days=2), settings, empty)


def test_timestamp_ties_new_arrivals_and_repeated_pages_preserve_feed_coverage() -> None:
    """Known IDs do not terminate traversal, and arrivals after run start cannot advance it."""
    window = SourceWindow(NOW, RetrievalSettings(historical_backstop_days=1), FeedTracking())
    traversal = ChronologicalTraversal("comments", window)
    first = traversal.observe(
        [entry("future", -1), entry("new", 0), entry("tie-a", 24)], mode_verified=True
    )
    assert [item.source_identity for item in first] == ["new", "tie-a"]
    with pytest.raises(AudreError, match="incomplete"):
        traversal.completion()
    second = traversal.observe(
        [entry("future-2", -2), entry("tie-a", 24), entry("tie-b", 24), entry("boundary", 25)],
        mode_verified=True,
    )
    assert [item.source_identity for item in second] == ["tie-b"]
    completion = traversal.completion()
    assert completion.reason == "cutoff_reached" and completion.newest_timestamp == NOW
    assert {item.source_identity for item in completion.observations} == {"new", "tie-a", "tie-b"}
    assert completion.boundary_timestamp == NOW - timedelta(hours=25)


def test_pinned_placements_and_recommendations_cannot_end_the_chronological_stream() -> None:
    """Only an ordinary chronological entry can establish the old cutoff boundary."""
    traversal = ChronologicalTraversal(
        "posts", SourceWindow(NOW, RetrievalSettings(historical_backstop_days=1), FeedTracking())
    )
    observed = traversal.observe(
        [
            entry("old-pinned", 200).model_copy(update={"placement": "pinned"}),
            FeedEntry(source_identity="recommendation", placement="non_feed"),
            entry("ordinary", 10),
            entry("fresh-pinned", 1).model_copy(update={"placement": "pinned"}),
        ],
        mode_verified=True,
    )
    assert {item.source_identity for item in observed} == {"ordinary", "fresh-pinned"}
    with pytest.raises(AudreError, match="incomplete"):
        traversal.completion()
    traversal.observe([entry("boundary", 25)], mode_verified=True)
    assert traversal.completion().newest_timestamp == NOW - timedelta(hours=1)


@pytest.mark.parametrize(
    "entries",
    [
        [entry("old", 200), entry("surprise", 2)],
        [FeedEntry(source_identity="missing-date")],
        [entry("same", 2), entry("same", 3)],
    ],
)
def test_entire_batch_must_be_valid_before_accepting_a_cutoff(entries: list[FeedEntry]) -> None:
    """An early old entry cannot conceal later disorder or missing timestamp evidence."""
    traversal = ChronologicalTraversal(
        "posts", SourceWindow(NOW, RetrievalSettings(), FeedTracking())
    )
    with pytest.raises(AudreError):
        traversal.observe(entries, mode_verified=True)
    assert traversal.observations == {}
    with pytest.raises(AudreError, match="incomplete"):
        traversal.completion()


def test_ordering_is_validated_between_pages_and_for_already_known_entries() -> None:
    """Virtualized overlap is valid, but newly discovered or reordered newer entries are not."""
    traversal = ChronologicalTraversal(
        "posts", SourceWindow(NOW, RetrievalSettings(), FeedTracking())
    )
    traversal.observe([entry("one", 2), entry("two", 3)], mode_verified=True)
    traversal.observe([entry("one", 2), entry("two", 3), entry("three", 4)], mode_verified=True)
    for entries in ([entry("late", 1)], [entry("three", 4), entry("one", 2)]):
        with pytest.raises(AudreError, match="ordering violation"):
            traversal.observe(entries, mode_verified=True)


def test_reversal_margin_protects_cutoff_ties_across_pages() -> None:
    """An older post within the margin can still be followed by an eligible post."""
    window = SourceWindow(NOW, RetrievalSettings(), FeedTracking())
    margin = timedelta(seconds=3)
    traversal = ChronologicalTraversal("posts", window, max_reversal=margin)
    near = FeedEntry(source_identity="near", created_at=window.cutoff - margin)
    tie = FeedEntry(source_identity="tie", created_at=window.cutoff)
    older = FeedEntry(source_identity="older", created_at=window.cutoff - timedelta(seconds=4))
    assert traversal.observe([near], mode_verified=True) == []
    assert traversal.reason is None
    assert traversal.observe([tie], mode_verified=True)[0].created_at == window.cutoff
    assert traversal.reason is None
    assert traversal.observe([tie, older], mode_verified=True) == []
    result = traversal.completion()
    assert result.boundary_timestamp == older.created_at
    assert [item.source_identity for item in result.observations] == ["tie"]


def test_near_cutoff_requires_true_exhaustion_if_no_older_post_arrives() -> None:
    """A truncated feed inside the ordering margin still fails closed."""
    window = SourceWindow(NOW, RetrievalSettings(), FeedTracking())
    second = timedelta(seconds=1)
    traversal = ChronologicalTraversal("posts", window, max_reversal=second)
    near = FeedEntry(source_identity="near", created_at=window.cutoff - second)
    with pytest.raises(AudreError, match="truncated"):
        traversal.observe([near], mode_verified=True, truncated=True)
    traversal.observe([near], mode_verified=True, exhausted=True)
    assert traversal.completion().reason == "feed_exhausted"


@pytest.mark.parametrize("split", [False, True])
def test_reversals_cannot_accumulate_within_or_between_pages(split: bool) -> None:
    """Successive one-second steps must stay within one second of the oldest post."""
    window = SourceWindow(NOW, RetrievalSettings(), FeedTracking())
    entries = [
        FeedEntry(source_identity=str(i), created_at=NOW - timedelta(seconds=i)) for i in (2, 1, 0)
    ]
    strict = ChronologicalTraversal("posts", window)
    with pytest.raises(AudreError, match="ordering violation"):
        strict.observe(entries[:2], mode_verified=True)
    traversal = ChronologicalTraversal("posts", window, max_reversal=timedelta(seconds=1))
    if split:
        traversal.observe(entries[:2], mode_verified=True)
    with pytest.raises(AudreError, match="ordering violation"):
        traversal.observe(entries[2:] if split else entries, mode_verified=True)
    assert list(traversal.observations) == (["2", "1"] if split else [])


def test_empty_source_requires_positive_exhaustion_and_settled_loading() -> None:
    """Missing selectors, ongoing loading, and source truncation cannot prove completion."""
    window = SourceWindow(NOW, RetrievalSettings(), FeedTracking())
    traversal = ChronologicalTraversal("posts", window)
    traversal.observe([], mode_verified=True)
    with pytest.raises(AudreError, match="incomplete"):
        traversal.completion()
    for kwargs in (
        {"mode_verified": False},
        {"mode_verified": True, "truncated": True},
        {"mode_verified": True, "settled": False, "exhausted": True},
        {"mode_verified": True, "truncated": True, "exhausted": True},
    ):
        with pytest.raises(AudreError):
            traversal.observe([], **kwargs)
    traversal.observe([], mode_verified=True, exhausted=True)
    assert traversal.completion().newest_timestamp is None
    assert traversal.completion().reason == "feed_exhausted"
    loading = ChronologicalTraversal("posts", window)
    loading.observe([entry("old", 200)], mode_verified=True, settled=False)
    with pytest.raises(AudreError, match="incomplete"):
        loading.completion()
    loading.observe([entry("old", 200)], mode_verified=True)
    assert loading.completion().reason == "cutoff_reached"


def test_virtualized_progress_uses_ids_cursors_and_confirmed_expansions() -> None:
    """Shrinking DOM counts do not imply stalls, and repeated evidence cannot reset a stall."""
    progress = TraversalProgress()
    assert progress.loaded(["a", "b", "c"], cursor="page-1")
    assert progress.loaded(["d"], cursor="page-2")
    assert not progress.loaded(["d"], cursor="page-2")
    assert not progress.loaded(["d"], cursor="page-2")
    assert progress.loaded(["d"], completed_controls=["d:replies"])
    assert progress.stalled == 0
    assert progress.loaded(["d"], content_revisions=["d:full-text-digest"])
    for _ in range(2):
        assert not progress.loaded(
            ["d"], completed_controls=["d:replies"], content_revisions=["d:full-text-digest"]
        )
    with pytest.raises(AudreError, match="three completed loads"):
        progress.loaded(["d"])


def test_repeated_pagination_cursor_is_a_failure_even_if_content_changed() -> None:
    """A return to a previously traversed page cannot masquerade as forward progress."""
    progress = TraversalProgress()
    progress.loaded(["a"], cursor="first")
    progress.loaded(["b"], cursor="second")
    with pytest.raises(AudreError, match="previously visited"):
        progress.loaded(["c"], cursor="first")


def test_scroll_positioning_does_not_count_as_a_completed_load_attempt() -> None:
    """Moving down a tall loaded page must not exhaust the stalled-loader allowance."""
    progress = TraversalProgress()
    progress.loaded(["a"])
    for _ in range(10):
        assert not progress.loaded(["a"], completed_load=False)
    assert progress.stalled == 0
    progress.loaded(["a"])
    progress.loaded(["a"])
    with pytest.raises(AudreError, match="three completed loads"):
        progress.loaded(["a"])


def test_retry_reuses_fixed_boundary_and_deadline_without_charging_other_target_start() -> None:
    """Both passes and automatic waits consume the same target budget across replay."""
    clock = MonotonicClock()
    attempt = CollectionAttempt(NOW + timedelta(microseconds=456789), clock)
    first = CollectionScope(
        entity="reddit_subreddits", site="reddit", target="https://www.reddit.com/r/fixture/"
    )
    deadline = attempt.target(first, 100)
    clock.advance(60)
    assert attempt.target(first, 100) is deadline
    assert attempt.run_start == NOW
    assert deadline.timeout_ms() == 15000
    clock.advance(30)
    assert deadline.timeout_ms() == 10000
    other = first.model_copy(update={"entity": "other"})
    assert attempt.target(other, 100).elapsed == 0
    with pytest.raises(AudreError, match="timeout changed"):
        attempt.target(first, 200)
    clock.advance(10)
    with pytest.raises(AudreError, match="deadline exhausted"):
        attempt.target(first, 100)
    attempt.target(other, 100).check()


def test_only_explicit_interactive_login_pauses_deadline_even_on_exception() -> None:
    """A human handoff is excluded; automatic waits and an already exhausted budget are not."""
    clock = MonotonicClock()
    deadline = TargetDeadline(100, clock)
    clock.advance(30)
    with pytest.raises(RuntimeError, match="login abandoned"):
        with deadline.interactive_login():
            clock.advance(500)
            assert deadline.elapsed == 30
            with pytest.raises(AudreError, match="already active"):
                with deadline.interactive_login():
                    pytest.fail("Nested handoff must not be entered")
            raise RuntimeError("login abandoned")
    assert deadline.elapsed == 30
    clock.advance(69)
    assert deadline.timeout_ms() == 1000
    clock.advance(1)
    with pytest.raises(AudreError, match="deadline exhausted"):
        with deadline.interactive_login():
            pytest.fail("Expired budget must not be forgiven")


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan")])
def test_deadline_requires_a_finite_positive_budget(seconds: float) -> None:
    """Resource protection cannot be disabled through nonfinite or nonpositive settings."""
    with pytest.raises(ValueError, match="positive and finite"):
        TargetDeadline(seconds)


def test_source_confirmed_target_alias_preserves_discovery_and_retry_budget() -> None:
    """Resolving a group vanity name must not start a fresh timeout or cross entity scope."""
    clock = MonotonicClock()
    attempt = CollectionAttempt(NOW, clock)
    requested = CollectionScope(
        entity="facebook_groups", site="facebook", target="https://www.facebook.com/groups/vanity/"
    )
    canonical = requested.model_copy(update={"target": "https://www.facebook.com/groups/123/"})
    deadline = attempt.target(requested, 100)
    clock.advance(40)
    assert attempt.resolve_target(requested, canonical) is deadline
    assert attempt.target(canonical, 100).elapsed == 40
    assert attempt.target(requested, 100) is deadline
    with pytest.raises(AudreError, match="entity or site"):
        attempt.resolve_target(requested, canonical.model_copy(update={"entity": "other"}))


def test_resolving_two_known_aliases_combines_both_recovery_allowances() -> None:
    """Canonicalization cannot refill read retries or browser restarts already consumed."""
    clock = MonotonicClock()
    attempt = CollectionAttempt(NOW, clock)
    requested = CollectionScope(
        entity="facebook", site="facebook", target="https://www.facebook.com/groups/vanity/"
    )
    canonical = requested.model_copy(update={"target": "https://www.facebook.com/groups/123/"})
    first = attempt.target(requested, 100)
    first.read_retries, first.browser_restarts = 2, 1
    clock.advance(10)
    second = attempt.target(canonical, 100)
    second.read_retries, second.browser_restarts = 3, 1
    resolved = attempt.resolve_target(requested, canonical)
    assert resolved.read_retries == 5 and resolved.browser_restarts == 2
    assert resolved.elapsed == 10
    assert attempt.target(requested, 100) is attempt.target(canonical, 100) is resolved


def test_target_created_during_site_cooldown_starts_with_a_paused_clock() -> None:
    """A startup response can throttle a site before its first target reader is constructed."""
    clock = MonotonicClock()
    attempt = CollectionAttempt(NOW, clock)
    reddit = CollectionScope(
        entity="reddit", site="reddit", target="https://www.reddit.com/r/fixture/"
    )
    facebook = CollectionScope(
        entity="facebook", site="facebook", target="https://www.facebook.com/groups/123/"
    )
    other = attempt.target(facebook, 1200)
    with attempt.site_cooldown("reddit"):
        clock.advance(10)
        current = attempt.target(reddit, 30)
        clock.advance(900)
        assert current.elapsed == 0
        assert other.elapsed == 910
        current.check()
    clock.advance(5)
    assert current.elapsed == 5
    assert current.excluded == 900
