"""Describe finite dashboard values, bounded time series and collected-data scope."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, Field

from audre.analytics.contracts import AnalyticsRequest
from audre.analytics.providers import ProviderResults
from audre.domain.contracts import Contract
from audre.domain.browse import EntitySummary, EntityTab, TargetPage


class TimeBucket(Contract):
    """Represent a half-open UTC interval clipped to the selected observation window."""

    start: AwareDatetime
    end: AwareDatetime
    label: str
    records: int = Field(default=0, ge=0)
    posts: int | None = Field(default=0, ge=0)
    comments: int | None = Field(default=0, ge=0)
    unclassified: int | None = Field(default=0, ge=0)


class DistributionBucket(Contract):
    """Count selected posts in a documented observed-comment range."""

    label: Literal["0", "1–5", "6–20", "21–100", "101+"]
    posts: int = Field(ge=0)


class DiscussionSummary(Contract):
    """Describe all observed descendants of a selected post cohort, including zeroes."""

    posts: int = Field(ge=0)
    comments: int = Field(ge=0)
    mean: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    median: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    distribution: list[DistributionBucket] = Field(min_length=5, max_length=5)


class FeedEvidence(Contract):
    """A retained target/feed boundary, not a wall-clock completion time or full history."""

    entity: str
    site: str
    target: str
    feed: str
    last_completed_run: AwareDatetime = Field(
        description="Successful collection's run-start boundary; not its finish time or proof of continuous coverage."
    )
    newest_source_time: AwareDatetime | None = Field(
        description="Newest source timestamp seen in this feed; null when no dated source item was observed."
    )
    published_at: AwareDatetime = Field(
        description="Time AUDRE committed this retained feed boundary."
    )


class AnalyticsDashboard(Contract):
    """Keep generic measures available when optional source calculations are unavailable."""

    request: AnalyticsRequest
    watermark: int = Field(ge=0)
    records: int = Field(ge=0)
    source_start: AwareDatetime | None = None
    source_end: AwareDatetime | None = None
    unknown_source_dates: int = Field(default=0, ge=0)
    unknown_selected_dates: int = Field(default=0, ge=0)
    posts: int | None = Field(default=None, ge=0)
    comments: int | None = Field(default=None, ge=0)
    unclassified: int | None = Field(default=None, ge=0)
    orphan_comments: int | None = Field(default=None, ge=0)
    bucket: Literal["day", "week", "month"]
    series: list[TimeBucket] = Field(default_factory=list, max_length=1000)
    discussion: DiscussionSummary | None = None
    latest_publication: AwareDatetime | None = Field(
        default=None,
        description="Latest successful record or verified-empty feed publication in this entity/target, independent of selected date bounds.",
    )
    feeds: list[FeedEvidence] = Field(
        default_factory=list,
        max_length=100,
        description="Up to 100 retained target/feed boundaries; empty feeds count as collection evidence, not source activity.",
    )
    next_feed_cursor: str | None = Field(
        default=None,
        description="Pass as feed_cursor with unchanged selection for remaining feed coverage; null when complete. Restart if data or permissions changed.",
    )
    provider: ProviderResults = Field(default_factory=ProviderResults)
    notices: list[str] = Field(default_factory=list)


class AnalyticsView(Contract):
    """Keep dashboard, all-time header and navigation within one committed snapshot."""

    dashboard: AnalyticsDashboard
    summary: EntitySummary
    tabs: list[EntityTab]
    targets: TargetPage
