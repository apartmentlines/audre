"""Verify layered read recovery budgets, cancellation and fail-closed behavior."""

from __future__ import annotations

from audre.sites.traversal import TargetDeadline

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

import pytest
from playwright.sync_api import TimeoutError as BrowserTimeout

from audre.domain.contracts import Event
from audre.domain.errors import AudreError, ErrorCategory, AuthenticationRequired
from audre.domain.interfaces import CollectionBrowserOperations
from audre.domain.retrieval import CollectionScope
from audre.sites.recovery import ReadRecovery
from audre.sites.traversal import CollectionAttempt


class RecoveryFixture:
    """Provide deterministic time and distinct page lifetimes without any source traffic."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now: float = 0.0
        self.events: list[Event] = []
        self.attempt: CollectionAttempt = CollectionAttempt(
            datetime.now(UTC), clock=lambda: self.now
        )
        self.scope: CollectionScope = CollectionScope(
            entity="facebook_groups",
            site="facebook",
            target="https://www.facebook.com/groups/123/",
        )
        self.deadline: TargetDeadline = self.attempt.target(self.scope, 100)
        self.pages: int = 0
        self.closed: int = 0
        self.restarts: int = 0
        self.cancelled: bool = False
        monkeypatch.setattr("audre.sites.recovery.sleep", self.advance)

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def check(self) -> None:
        if self.cancelled:
            raise AudreError("Cancelled", ErrorCategory.CANCELLATION)

    def recover_read[T](self, operation: Callable[[], T]) -> T:
        return operation()

    def renew_page(self) -> None:
        self.pages += 1
        self.closed += 1

    def restart(self) -> None:
        self.restarts += 1

    def recovery(self, *, fresh_page: bool = True) -> ReadRecovery:
        return ReadRecovery(
            cast(CollectionBrowserOperations, cast(object, self)),
            self.deadline,
            self.check,
            self.events.append,
            site="facebook",
            target=self.scope.target,
            source_id="43",
            fresh_page=fresh_page,
        )


def test_read_escalates_to_fresh_page_with_bounded_target_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = RecoveryFixture(monkeypatch)
    calls = 0

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        nonlocal calls
        calls += 1
        if calls < 3:
            raise BrowserTimeout("incomplete")
        return "complete"

    assert fixture.recovery().run(read) == "complete"
    assert calls == 3 and fixture.pages == fixture.closed == 2
    assert fixture.deadline.read_retries == 2
    assert fixture.restarts == 0
    assert [event.details["recovery"] for event in fixture.events] == [
        "fresh_page",
        "fresh_page",
    ]
    assert fixture.now == pytest.approx(3)


@pytest.mark.parametrize("used_retries", [0, 5])
def test_broken_page_is_replaced_on_the_next_allowed_retry(
    monkeypatch: pytest.MonkeyPatch, used_retries: int
) -> None:
    """Recover an unreloadable document even when only one target retry remains."""
    fixture = RecoveryFixture(monkeypatch)
    fixture.deadline.read_retries = used_retries
    calls = 0

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        nonlocal calls
        calls += 1
        if fixture.pages == 0:
            raise BrowserTimeout("document remains broken across reloads")
        return "complete"

    assert fixture.recovery().run(read) == "complete"
    assert calls == 2
    assert fixture.pages == fixture.closed == 1
    assert fixture.deadline.read_retries == used_retries + 1
    assert [event.details["recovery"] for event in fixture.events] == ["fresh_page"]


def test_exhausted_read_cannot_trigger_a_whole_target_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expose retry exhaustion as terminal to the outer execution policy."""
    fixture = RecoveryFixture(monkeypatch)

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        raise BrowserTimeout("incomplete")

    with pytest.raises(AudreError) as error:
        fixture.recovery().run(read)
    assert error.value.category == ErrorCategory.EXHAUSTED
    assert fixture.deadline.read_retries == 6
    assert fixture.restarts == 2


def test_feed_recovery_preserves_its_page_when_replacement_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retry the complete initial feed read without replacing its captured page."""
    fixture = RecoveryFixture(monkeypatch)
    calls = 0

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        nonlocal calls
        calls += 1
        if calls == 1:
            raise BrowserTimeout("incomplete")
        return "complete"

    assert fixture.recovery(fresh_page=False).run(read) == "complete"
    assert calls == 2 and fixture.pages == 0
    assert fixture.events[0].details["recovery"] == "reopen"


def test_retry_that_cannot_fit_the_deadline_is_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An almost-expired target cannot gain time by replaying its completed passes."""
    fixture = RecoveryFixture(monkeypatch)
    fixture.now = 99.5

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        raise BrowserTimeout("incomplete")

    with pytest.raises(AudreError) as error:
        fixture.recovery().run(read)
    assert error.value.category == ErrorCategory.EXHAUSTED
    assert fixture.deadline.read_retries == fixture.pages == 0


def test_target_budget_survives_replays_and_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = RecoveryFixture(monkeypatch)
    calls = 0

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        nonlocal calls
        calls += 1
        raise BrowserTimeout("incomplete")

    for expected in (6, 6, 6, 6):
        with pytest.raises(AudreError) as error:
            fixture.recovery().run(read)
        assert error.value.category == ErrorCategory.EXHAUSTED
        assert fixture.deadline.read_retries == expected
        fixture.attempt.begin_replay()
        alias = fixture.scope.model_copy(update={"target": "https://www.facebook.com/groups/456/"})
        assert fixture.attempt.resolve_target(fixture.scope, alias) is fixture.deadline
    assert calls == 12
    assert fixture.restarts == 2


@pytest.mark.parametrize("failures", [3, 8])
def test_browser_restart_recovers_the_same_read_with_the_full_target_allowance(
    monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    """Use browser escalation without asking the caller to replay completed reads."""
    fixture = RecoveryFixture(monkeypatch)
    completed = ["earlier discussion"]
    calls = 0

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        nonlocal calls
        calls += 1
        if calls <= failures:
            raise BrowserTimeout("incomplete")
        return "current discussion"

    completed.append(fixture.recovery().run(read))
    assert completed == ["earlier discussion", "current discussion"]
    assert calls == failures + 1
    recoveries = [event.details["recovery"] for event in fixture.events]
    assert (
        recoveries
        == [
            "fresh_page",
            "fresh_page",
            "browser_restart",
            "fresh_page",
            "fresh_page",
            "browser_restart",
            "fresh_page",
            "fresh_page",
        ][:failures]
    )
    assert fixture.deadline.read_retries + fixture.restarts == failures


def test_separate_failed_reads_share_browser_restart_and_local_retry_allowances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new discussion cannot refill either target-wide recovery counter."""
    fixture = RecoveryFixture(monkeypatch)
    for _ in range(2):
        calls = 0

        def read(browser: CollectionBrowserOperations) -> str:
            del browser
            nonlocal calls
            calls += 1
            if calls <= 3:
                raise BrowserTimeout("incomplete")
            return "complete"

        assert fixture.recovery().run(read) == "complete"
    assert fixture.deadline.read_retries == 4 and fixture.restarts == 2


@pytest.mark.parametrize(
    "category",
    [
        ErrorCategory.HARD,
        ErrorCategory.AUTHENTICATION,
        ErrorCategory.CANCELLATION,
        ErrorCategory.RATE_LIMIT,
        ErrorCategory.EXHAUSTED,
    ],
)
def test_nontransient_failures_never_enter_ordinary_recovery(
    monkeypatch: pytest.MonkeyPatch, category: ErrorCategory
) -> None:
    fixture = RecoveryFixture(monkeypatch)

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        raise (
            AuthenticationRequired("Login needed")
            if category == ErrorCategory.AUTHENTICATION
            else AudreError("Stopped", category)
        )

    with pytest.raises(AudreError) as error:
        fixture.recovery().run(read)
    assert error.value.category == category
    assert fixture.deadline.read_retries == 0 and not fixture.events


def test_recovery_stops_on_cancellation_and_preserves_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = RecoveryFixture(monkeypatch)

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        raise BrowserTimeout("incomplete")

    def cancel(seconds: float) -> None:
        fixture.advance(seconds)
        fixture.cancelled = True

    monkeypatch.setattr("audre.sites.recovery.sleep", cancel)
    with pytest.raises(AudreError) as error:
        fixture.recovery().run(read)
    assert error.value.category == ErrorCategory.CANCELLATION
    assert fixture.now <= 0.1 and not fixture.pages
    fixture.cancelled = False
    fixture.now = 99.5
    with pytest.raises(AudreError):
        fixture.recovery().run(read)
    assert fixture.deadline.read_retries == 1


def test_browser_restart_time_is_charged_before_the_next_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow restart cannot let a read bypass the original target deadline."""
    fixture = RecoveryFixture(monkeypatch)
    calls = 0

    def restart() -> None:
        fixture.advance(100)

    def read(browser: CollectionBrowserOperations) -> str:
        del browser
        nonlocal calls
        calls += 1
        raise BrowserTimeout("incomplete")

    monkeypatch.setattr(fixture, "restart", restart)
    with pytest.raises(AudreError, match="deadline exhausted"):
        fixture.recovery().run(read)
    assert calls == 3 and fixture.deadline.browser_restarts == 1
