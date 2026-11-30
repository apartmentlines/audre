"""Verify layered read recovery budgets, cancellation and fail-closed behavior."""

from __future__ import annotations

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
        self.now = 0.0
        self.events: list[Event] = []
        self.attempt = CollectionAttempt(datetime.now(UTC), clock=lambda: self.now)
        self.scope = CollectionScope(
            entity="facebook_groups",
            site="facebook",
            target="https://www.facebook.com/groups/123/",
        )
        self.deadline = self.attempt.target(self.scope, 100)
        self.pages = 0
        self.closed = 0
        self.cancelled = False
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

    def recovery(self) -> ReadRecovery:
        return ReadRecovery(
            cast(CollectionBrowserOperations, self),
            self.deadline,
            self.check,
            self.events.append,
            site="facebook",
            target=self.scope.target,
            source_id="43",
        )


def test_read_escalates_to_fresh_page_with_bounded_target_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = RecoveryFixture(monkeypatch)
    calls = 0

    def read(browser: CollectionBrowserOperations) -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise BrowserTimeout("incomplete")
        return "complete"

    assert fixture.recovery().run(read) == "complete"
    assert calls == 3 and fixture.pages == fixture.closed == 1
    assert fixture.deadline.read_retries == 2
    assert [event.details["recovery"] for event in fixture.events] == [
        "reopen",
        "fresh_page",
    ]
    assert fixture.now == pytest.approx(3)


def test_target_budget_survives_replays_and_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = RecoveryFixture(monkeypatch)
    calls = 0

    def read(browser: CollectionBrowserOperations) -> str:
        nonlocal calls
        calls += 1
        raise BrowserTimeout("incomplete")

    for expected in (2, 4, 6, 6):
        with pytest.raises(AudreError) as error:
            fixture.recovery().run(read)
        assert error.value.category == ErrorCategory.TRANSIENT
        assert fixture.deadline.read_retries == expected
        fixture.attempt.begin_replay()
        alias = fixture.scope.model_copy(update={"target": "https://www.facebook.com/groups/456/"})
        assert fixture.attempt.resolve_target(fixture.scope, alias) is fixture.deadline
    assert calls == 10


@pytest.mark.parametrize(
    "category",
    [
        ErrorCategory.HARD,
        ErrorCategory.AUTHENTICATION,
        ErrorCategory.CANCELLATION,
        ErrorCategory.RATE_LIMIT,
    ],
)
def test_nontransient_failures_never_enter_ordinary_recovery(
    monkeypatch: pytest.MonkeyPatch, category: ErrorCategory
) -> None:
    fixture = RecoveryFixture(monkeypatch)

    def read(browser: CollectionBrowserOperations) -> str:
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
