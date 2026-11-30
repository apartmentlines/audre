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

    entity: str = Field(
        description="Entity namespace; combine with target to identify a community."
    )
    target: str = Field(description="Canonical target identifier to use in subsequent queries.")
    site: str | None = Field(
        default=None, description="Source site, or null without stored metadata."
    )
    name: str | None = Field(
        default=None, description="Latest observed display name; not unique or a query identifier."
    )
    description: str | None = Field(
        default=None, description="Latest observed community description; null if unavailable."
    )
    source_created_at: AwareDatetime | None = Field(
        default=None,
        description="Community creation date reported by the source, retained once known; null if unavailable.",
    )
    first_observed_at: AwareDatetime | None = Field(
        default=None,
        description="Earliest stored metadata observation time, not community creation or first discussion collection.",
    )
    last_observed_at: AwareDatetime | None = Field(
        default=None,
        description="Latest stored metadata observation time; use to judge freshness. Null means no metadata has been recorded.",
    )
    member_count: int | None = Field(
        default=None,
        description="Latest observed membership count (Reddit subscribers). Null means unavailable at that observation, not the last known count; zero is observed zero.",
    )
    member_count_observed_at: AwareDatetime | None = Field(
        default=None,
        description="Observation time for member_count, including an unavailable measurement; null means no membership observation.",
    )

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

    observed_at: AwareDatetime = Field(
        description="Source metadata observation time used for history ordering and time filters."
    )
    member_count: int | None = Field(
        description="Observed membership (Reddit subscribers); null is unavailable, zero is observed zero. Unchanged counts remain separate observations."
    )
    publication_id: int = Field(
        description="Publication that committed this observation; breaks ties between equal observation times."
    )


class MembershipPage(Contract):
    """Page newest observations first with a chronological continuation boundary."""

    observations: list[MembershipObservation]
    next_before: str | None = None
