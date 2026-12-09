"""Persist supervisor decisions separately from AUDRE's authoritative run state."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Model(BaseModel):
    """Reject unknown persisted fields instead of silently losing decisions."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")


class RepairResult(Model):
    """The complete machine-readable contract for one repair session."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    outcome: Literal["fixed", "healthy", "failed"]
    summary: str = Field(min_length=1)
    evidence: list[str] = Field(min_length=1)

    @field_validator("summary")
    @classmethod
    def nonempty_summary(cls, value: str) -> str:
        """Reject whitespace-only summaries."""
        if not value.strip():
            raise ValueError("Repair summary must not be blank")
        return value

    @field_validator("evidence")
    @classmethod
    def nonempty_evidence(cls, value: list[str]) -> list[str]:
        """Require concrete evidence or an explanation of its absence."""
        if any(not entry.strip() for entry in value):
            raise ValueError("Repair evidence must not be blank")
        return value


class Settings(Model):
    """Freeze invocation paths and recovery limits for explicit resume."""

    profiles: list[str]
    codex_profile: str
    repository: Path
    directories: dict[str, Path]
    env_file: Path | None = None
    max_attempts: int = Field(default=3, ge=1)
    retry_delay: float = Field(default=600, ge=0, allow_inf_nan=False)
    progress_interval: float = Field(default=30, gt=0, allow_inf_nan=False)
    repair_timeout: float = Field(default=3600, gt=0, allow_inf_nan=False)

    def invocation(self) -> list[str]:
        """Forward the same installation and credentials to every AUDRE command."""
        arguments: list[str] = []
        for name, path in self.directories.items():
            arguments.extend([f"--{name.replace('_', '-')}", str(path)])
        if self.env_file is not None:
            arguments.extend(["--env-file", str(self.env_file)])
        return [*arguments, "--non-interactive", "--json"]


class Attempt(Model):
    """Keep the collection and repair evidence for one target execution."""

    directory: Path
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    pid: int | None = None
    run_id: str | None = None
    exit_code: int | None = None
    error: str | None = None
    cancelled: bool = False
    repair: RepairResult | None = None
    repair_started: bool = False
    repair_finished: bool = False
    retry_at: datetime | None = None


class Target(Model):
    """One configured target; successful targets are never replayed on resume."""

    value: str
    status: Literal["pending", "running", "succeeded", "failed", "skipped"] = "pending"
    attempts: list[Attempt] = Field(default_factory=list)
    error: str | None = None

    @property
    def attempt_count(self) -> int:
        """Count budgeted executions while retaining cancelled runs as evidence."""
        return sum(not attempt.cancelled for attempt in self.attempts)


class Plan(Model):
    """Preserve configured target order and stop at the first unresolved target."""

    name: str
    configuration: dict[str, Any]
    targets: list[Target]


class Profile(Model):
    """Preserve configured plan order within one independent worker."""

    name: str
    configuration: dict[str, Any]
    plans: list[Plan]


class State(Model):
    """A durable queue ledger, not a replacement for AUDRE's run database."""

    version: Literal[1] = 1
    settings: Settings
    profiles: list[Profile] = Field(default_factory=list)
    fatal_error: str | None = None
