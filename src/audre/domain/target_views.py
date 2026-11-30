"""Describe stored targets and bounded membership observations for readers."""

from __future__ import annotations

from pydantic import AwareDatetime, Field

from audre.domain.contracts import Contract, Name


class TargetSelection(Contract):
    """Page an entity's stored targets by canonical identifier, searching names too."""

    entity: Name
    search: str = Field(default="", max_length=4096)
    after: str | None = Field(default=None, min_length=1, max_length=4096)
    limit: int = Field(default=50, ge=1, le=200)


class TargetInfo(Contract):
    """Keep source creation, metadata freshness and measurement freshness distinct."""

    entity: str
    target: str
    site: str | None = None
    name: str | None = None
    description: str | None = None
    source_created_at: AwareDatetime | None = None
    first_observed_at: AwareDatetime | None = None
    last_observed_at: AwareDatetime | None = None
    member_count: int | None = None
    member_count_observed_at: AwareDatetime | None = None

    @property
    def count_label(self) -> str:
        """Use the source's membership terminology without changing the stored field."""
        return "Subscribers" if self.site == "reddit" else "Members"


class TargetListing(Contract):
    """Return a bounded inventory, including targets without descriptive metadata."""

    targets: list[TargetInfo]
    next_after: str | None = None


class MembershipObservation(Contract):
    """Retain unavailable measurements and repeated counts as explicit observations."""

    observed_at: AwareDatetime
    member_count: int | None
    publication_id: int


class MembershipPage(Contract):
    """Page newest observations first with a chronological continuation boundary."""

    observations: list[MembershipObservation]
    next_before: str | None = None
