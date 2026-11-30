"""Apply nonpersistent profile overrides and independent model selection."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from audre.domain.contracts import Contract, Plan, Profile
from audre.domain.errors import ConfigurationError


class RunOverrides(Contract):
    """One invocation's explicitly selected execution settings."""

    headed: bool = False
    pacing: Literal["human", "fast"] | None = None
    execution_mode: Literal["sequential", "parallel"] | None = None
    plans: list[str] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)

    def apply(self, profile: Profile) -> Profile:
        """Return a new effective profile while retaining saved configuration."""
        changes: dict[str, object] = {}
        unknown = set(self.plans) - set(profile.plans)
        if unknown:
            raise ConfigurationError(
                f"Plans not selected by profile {profile.name}: {', '.join(sorted(unknown))}"
            )
        if self.plans:
            changes["plans"] = [name for name in profile.plans if name in self.plans]
        if self.headed:
            changes["headless"] = False
        if self.pacing is not None:
            changes["pacing"] = self.pacing
        if self.execution_mode is not None:
            changes["execution_mode"] = self.execution_mode
        return Profile.model_validate(profile.model_dump() | changes)

    def select_targets(self, plans: list[Plan]) -> list[Plan]:
        """Match exact configured target values, retaining plan and target order."""
        if not self.targets:
            return plans
        unknown = set(self.targets) - {target for plan in plans for target in plan.targets}
        if unknown:
            raise ConfigurationError(
                f"Targets not found in selected plans: {', '.join(sorted(unknown))}"
            )
        return [
            plan.model_copy(update={"targets": targets})
            for plan in plans
            if (targets := [target for target in plan.targets if target in self.targets])
        ]
