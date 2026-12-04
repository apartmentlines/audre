"""Verify persistent site cooldowns with fake time and no network traffic."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from random import Random
from threading import Event

import pytest
from pydantic import ValidationError

from audre.browser.rate_limits import RateLimitEvidence, SiteCooldown
from audre.config.rate_limits import RateLimitPolicy, RateLimitSettings
from audre.config.settings import ApplicationSettings
from audre.domain.errors import AudreError, ErrorCategory


class FakeTime:
    """Advance time through interruptible waits without sleeping."""

    def __init__(self) -> None:
        self.now: float = datetime(2026, 11, 29, tzinfo=UTC).timestamp()
        self.waits: list[float] = []

    def clock(self) -> float:
        """Return a stable UTC test clock."""
        return self.now

    def wait(self, seconds: float) -> None:
        """Record requested wait slices and advance the clock."""
        self.waits.append(seconds)
        self.now += seconds


def test_global_defaults_and_partial_site_overrides() -> None:
    settings = ApplicationSettings.model_validate(
        {
            "rate_limits": {
                "defaults": {"initial_cooldown_seconds": 1200},
                "sites": {"reddit": {"multiplier": 3}, "facebook": {"jitter_fraction": 0.2}},
            }
        }
    ).rate_limits
    reddit, facebook = settings.for_site("reddit"), settings.for_site("facebook")
    assert reddit.initial_cooldown_seconds == facebook.initial_cooldown_seconds == 1200
    assert reddit.multiplier == 3
    assert facebook.jitter_fraction == 0.2
    assert settings.for_site("example").multiplier == 2
    with pytest.raises(ValidationError):
        RateLimitSettings.model_validate({"sites": {"reddit": {"multiplier": float("nan")}}})
    with pytest.raises(ValidationError):
        RateLimitSettings.model_validate({"sites": {"reddit": {"max_cooldown_seconds": 10}}})
    with pytest.raises(ValidationError):
        RateLimitSettings.model_validate({"sites": {"../reddit": {}}})


def test_header_evidence_and_site_specific_reset_interpretation() -> None:
    now = datetime(2026, 11, 29, tzinfo=UTC)
    headers = {
        "Retry-After": format_datetime(now + timedelta(seconds=600), usegmt=True),
        "X-Ratelimit-Used": "100",
        "X-Ratelimit-Remaining": "0.0",
        "X-Ratelimit-Reset": "1200",
        "Authorization": "must not be retained",
    }
    evidence = RateLimitEvidence.from_headers("reddit", 200, headers, now.timestamp())
    assert evidence.exhausted
    assert evidence.server_delay == 1200
    assert evidence.retry_after == 600
    assert evidence.used == 100
    assert "must not be retained" not in evidence.model_dump_json()
    other = RateLimitEvidence.from_headers("facebook", 429, headers, now.timestamp())
    assert not other.exhausted
    assert other.server_delay == 600
    invalid = RateLimitEvidence.from_headers(
        "reddit",
        429,
        {"retry-after": "nonsense", "x-ratelimit-remaining": "-1", "x-ratelimit-reset": "inf"},
        now.timestamp(),
    )
    assert invalid.server_delay == 0
    overflowing = RateLimitEvidence.from_headers(
        "reddit",
        429,
        {"retry-after": "9" * 500, "x-ratelimit-remaining": "0", "x-ratelimit-reset": "1e300"},
        now.timestamp(),
    )
    assert overflowing.server_delay == 0


def test_escalation_persists_across_restart_and_single_success(tmp_path: Path) -> None:
    clock, cancellation = FakeTime(), Event()
    policy = RateLimitPolicy(jitter_fraction=0)
    first = SiteCooldown(
        tmp_path, "reddit", policy, cancellation, clock=clock.clock, waiter=clock.wait
    )
    first.acquire()
    evidence = RateLimitEvidence(status=429)
    start = clock.now
    assert first.trip(evidence) == start + 900
    assert first.trip(evidence) == start + 900
    first.release()
    second = SiteCooldown(
        tmp_path, "reddit", policy, cancellation, clock=clock.clock, waiter=clock.wait
    )
    second.acquire()
    try:
        second.wait()
        assert clock.now == start + 900
        second.success()
        assert second.state.level == 1
        assert second.trip(evidence) == clock.now + 1800
        second.wait()
        assert second.trip(evidence) == clock.now + 3600
        second.wait()
        assert second.trip(evidence) == clock.now + 3600
        second.wait()
        for _ in range(4):
            second.success()
        clock.now += 600
        second.success()
        assert second.state.level == 0
        assert second.trip(evidence) == clock.now + 900
        assert max(clock.waits) <= 0.5
    finally:
        second.release()


def test_longer_server_timing_and_positive_jitter(tmp_path: Path) -> None:
    clock = FakeTime()
    circuit = SiteCooldown(
        tmp_path, "reddit", RateLimitPolicy(), Event(), clock=clock.clock, random=Random(2)
    )
    circuit.acquire()
    try:
        until = circuit.trip(RateLimitEvidence(status=429, retry_after=7200))
        assert clock.now + 7230 <= until <= clock.now + 7230 * 1.1
        extended = circuit.trip(RateLimitEvidence(status=429, retry_after=9000))
        assert extended >= clock.now + 9030
        assert circuit.state.level == 1
        assert circuit.trip(RateLimitEvidence(status=429)) == extended
    finally:
        circuit.release()


def test_distant_valid_server_date_preserves_minimum_without_jitter_overflow(
    tmp_path: Path,
) -> None:
    clock = FakeTime()
    date = datetime(9800, 1, 1, tzinfo=UTC)
    evidence = RateLimitEvidence.from_headers(
        "reddit", 429, {"retry-after": format_datetime(date, usegmt=True)}, clock.now
    )
    circuit = SiteCooldown(
        tmp_path,
        "reddit",
        RateLimitPolicy(jitter_fraction=1),
        Event(),
        clock=clock.clock,
        random=Random(2),
    )
    circuit.acquire()
    try:
        until = circuit.trip(evidence)
        assert until >= date.timestamp() + 30
        assert datetime.fromtimestamp(until, UTC).year <= 9999
    finally:
        circuit.release()


def test_cancellation_preserves_cooldown_and_interrupts_owner_contention(tmp_path: Path) -> None:
    clock, cancellation = FakeTime(), Event()
    owner = SiteCooldown(tmp_path, "reddit", RateLimitPolicy(), cancellation, clock=clock.clock)
    owner.acquire()
    owner.trip(RateLimitEvidence(status=429))
    deadline = owner.state.blocked_until
    waiter = SiteCooldown(
        tmp_path,
        "reddit",
        RateLimitPolicy(),
        cancellation,
        clock=clock.clock,
        waiter=lambda seconds: cancellation.set(),
    )
    try:
        with pytest.raises(AudreError) as caught:
            waiter.acquire()
        assert caught.value.category == ErrorCategory.CANCELLATION
        assert waiter.lease.stream is None
        with pytest.raises(AudreError) as caught:
            owner.wait()
        assert caught.value.category == ErrorCategory.CANCELLATION
        assert owner.state.blocked_until == deadline
    finally:
        owner.release()


def test_wait_honors_late_server_evidence_without_opening_a_new_round(tmp_path: Path) -> None:
    clock = FakeTime()
    policy = RateLimitPolicy(initial_cooldown_seconds=2, jitter_fraction=0, server_margin_seconds=0)
    circuit = SiteCooldown(
        tmp_path, "reddit", policy, Event(), clock=clock.clock, waiter=clock.wait
    )
    circuit.acquire()
    received = False

    def dispatch() -> None:
        nonlocal received
        if not received:
            received = True
            circuit.trip(RateLimitEvidence(status=429, retry_after=10), same_round=True)

    try:
        start = clock.now
        circuit.trip(RateLimitEvidence(status=429))
        circuit.wait(dispatch)
        assert clock.now == start + 10.5
        assert circuit.state.level == 1
    finally:
        circuit.release()
