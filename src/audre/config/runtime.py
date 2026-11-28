"""Apply nonpersistent profile overrides and independent model selection."""

from __future__ import annotations

from typing import Literal

from audre.domain.contracts import Contract, Profile


class RunOverrides(Contract):
    """One invocation's explicitly selected execution settings."""

    headed: bool = False
    pacing: Literal["human", "fast"] | None = None
    execution_mode: Literal["sequential", "parallel"] | None = None

    def apply(self, profile: Profile) -> Profile:
        """Return a new effective profile while retaining saved configuration."""
        changes: dict[str, object] = {}
        if self.headed:
            changes["headless"] = False
        if self.pacing is not None:
            changes["pacing"] = self.pacing
        if self.execution_mode is not None:
            changes["execution_mode"] = self.execution_mode
        return Profile.model_validate(profile.model_dump() | changes)
