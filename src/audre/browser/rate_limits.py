"""Coordinate durable site cooldowns without storing source content or credentials."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import math
import os
from pathlib import Path
from random import Random
from threading import Event as Cancellation
from time import time

from pydantic import Field, TypeAdapter, ValidationError

from audre.config.rate_limits import RateLimitPolicy
from audre.domain.contracts import Contract, Name
from audre.domain.errors import AudreError, ErrorCategory
from audre.storage.locks import FileLease, OwnershipUnavailable


class RateLimitEvidence(Contract):
    """Retain only parsed numeric retry and quota evidence from one response."""

    status: int
    retry_after: float | None = None
    used: float | None = None
    remaining: float | None = None
    reset_after: float | None = None

    @staticmethod
    def number(value: str | None) -> float | None:
        """Ignore malformed, negative, nonfinite or unrepresentable delay values."""
        try:
            number = float(value) if value is not None else None
        except ValueError, OverflowError:
            return None
        if number is None or not math.isfinite(number) or number < 0:
            return None
        return number

    @classmethod
    def from_headers(
        cls, site: str, status: int, headers: Mapping[str, str], now: float
    ) -> RateLimitEvidence:
        """Interpret Reddit quota deltas only for Reddit, never other sites."""
        normalized = {key.lower(): value.strip() for key, value in headers.items()}
        raw = normalized.get("retry-after")
        retry = cls.number(raw) if raw is not None and raw.isdecimal() else None
        if raw is not None and retry is None:
            try:
                instant = parsedate_to_datetime(raw)
                if instant.tzinfo is None:
                    instant = instant.replace(tzinfo=UTC)
                retry = max(0.0, instant.timestamp() - now)
            except TypeError, ValueError, OverflowError, OSError:
                pass
        latest = datetime.max.replace(tzinfo=UTC).timestamp() - now - 86400
        reset = cls.number(normalized.get("x-ratelimit-reset")) if site == "reddit" else None
        return cls(
            status=status,
            retry_after=retry if retry is not None and retry <= latest else None,
            used=cls.number(normalized.get("x-ratelimit-used")) if site == "reddit" else None,
            remaining=(
                cls.number(normalized.get("x-ratelimit-remaining")) if site == "reddit" else None
            ),
            reset_after=reset if reset is not None and reset <= latest else None,
        )

    @property
    def exhausted(self) -> bool:
        """Distinguish positive quota evidence from a missing or malformed header."""
        return self.remaining == 0 and self.reset_after is not None

    @property
    def server_delay(self) -> float:
        """Honor the longest applicable server timing without treating reset as an epoch."""
        return max(self.retry_after or 0, (self.reset_after or 0) if self.exhausted else 0)


class RateLimitState(Contract):
    """Persist operational timing only, independently of record publication."""

    blocked_until: float = Field(default=0, ge=0, allow_inf_nan=False)
    level: int = Field(default=0, ge=0)
    recovery_started: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    successful_reads: int = Field(default=0, ge=0)


class SiteCooldown:
    """Hold one site's browser ownership and atomically persist its recovery history.

    :param directory: Shared installation state directory, independent of profile.
    :param site: Validated registry site identifier.
    :param policy: Resolved installation and site cooldown settings.
    """

    def __init__(
        self,
        directory: Path,
        site: str,
        policy: RateLimitPolicy,
        cancellation: Cancellation,
        *,
        clock: Callable[[], float] = time,
        waiter: Callable[[float], object] | None = None,
        random: Random | None = None,
    ) -> None:
        self.site: str = TypeAdapter(Name).validate_python(site)
        self.policy: RateLimitPolicy = policy
        self.cancellation: Cancellation = cancellation
        self.clock: Callable[[], float] = clock
        self.waiter: Callable[[float], object] = waiter or cancellation.wait
        self.random: Random = random or Random()
        self.directory: Path = directory / "rate-limits"
        self.path: Path = self.directory / f"{site}.json"
        self.lease: FileLease = FileLease(self.directory / f"{site}.lock")
        self.state: RateLimitState = RateLimitState()

    def check(self) -> None:
        """Make long cooldowns and ownership contention promptly cancellable."""
        if self.cancellation.is_set():
            raise AudreError("Site cooldown cancelled", ErrorCategory.CANCELLATION)

    def acquire(self) -> None:
        """Serialize all automated contexts for this site before any browser launch."""
        while True:
            self.check()
            try:
                self.lease.acquire()
                break
            except OwnershipUnavailable:
                self.waiter(0.25)
        try:
            if self.path.exists():
                self.state = RateLimitState.model_validate_json(self.path.read_bytes())
        except (OSError, ValidationError) as exc:
            self.release()
            raise AudreError("Cannot read durable site cooldown state") from exc

    def release(self) -> None:
        """Release browser ownership while retaining the recovery deadline on disk."""
        self.lease.release()

    def save(self) -> None:
        """Replace private timing state atomically while holding the site lease."""
        if self.lease.stream is None:
            raise AudreError("Site cooldown state requires exclusive ownership")
        temporary = self.path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(self.state.model_dump_json())
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self.path)

    def trip(self, evidence: RateLimitEvidence, *, same_round: bool = False) -> float:
        """Extend the circuit once per recovery round; concurrent failures cannot shorten it."""
        now = self.clock()
        if self.state.blocked_until > now or same_round:
            delay = evidence.server_delay
            if delay:
                self.state.blocked_until = max(
                    self.state.blocked_until, now + delay + self.policy.server_margin_seconds
                )
            self.save()
            return self.state.blocked_until
        level = self.state.level
        initial, maximum = self.policy.initial_cooldown_seconds, self.policy.max_cooldown_seconds
        if self.policy.multiplier == 1:
            fallback = initial
        else:
            exponent = min(level, math.ceil(math.log(maximum / initial, self.policy.multiplier)))
            fallback = min(maximum, initial * self.policy.multiplier**exponent)
        server = evidence.server_delay
        delay = max(fallback, server + self.policy.server_margin_seconds if server else 0)
        latest = datetime.max.replace(tzinfo=UTC).timestamp() - 1
        jitter = delay * self.random.uniform(0, self.policy.jitter_fraction)
        until = now + delay + min(jitter, max(0, latest - now - delay))
        try:
            datetime.fromtimestamp(until, UTC)
        except (ValueError, OverflowError, OSError) as exc:
            raise AudreError("Server cooldown timing exceeds supported date range") from exc
        self.state.blocked_until = until
        self.state.level += 1
        self.state.recovery_started = None
        self.state.successful_reads = 0
        self.save()
        return until

    def wait(self, heartbeat: Callable[[], None] | None = None) -> None:
        """Wait without network probes, retaining the circuit if cancelled."""
        while True:
            self.check()
            remaining = self.state.blocked_until - self.clock()
            if remaining <= 0:
                return
            self.waiter(min(remaining, 0.5))
            if heartbeat is not None:
                heartbeat()

    def success(self) -> None:
        """Reset escalation only after multiple completed reads over a sustained recovery window."""
        if not self.state.level or self.state.blocked_until > self.clock():
            return
        now = self.clock()
        if self.state.recovery_started is None:
            self.state.recovery_started = now
        self.state.successful_reads += 1
        if (
            self.state.successful_reads >= self.policy.recovery_successes
            and now - self.state.recovery_started >= self.policy.recovery_window_seconds
        ):
            self.state.level = 0
            self.state.successful_reads = 0
            self.state.recovery_started = None
        self.save()
