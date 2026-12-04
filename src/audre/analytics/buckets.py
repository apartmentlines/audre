"""Construct bounded UTC calendar intervals without inventing observation dates."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from audre.analytics.contracts import AnalyticsRequest
from audre.analytics.results import TimeBucket
from audre.domain.browse import BrowseError

type BucketSize = Literal["day", "week", "month"]


class CalendarBuckets:
    """Clip calendar buckets to explicit bounds or the extent of known selected dates."""

    LIMIT: int = 1000

    def __init__(
        self, request: AnalyticsRequest, first: datetime | None, last: datetime | None
    ) -> None:
        self.start: datetime | None = request.since if request.since is not None else first
        self.end: datetime | None = request.until
        if self.end is None and last is not None:
            try:
                self.end = last + timedelta(microseconds=1)
            except OverflowError as exc:
                raise BrowseError("Choose an explicit upper date bound before year 10000.") from exc
        span = self.end - self.start if self.start is not None and self.end is not None else None
        self.size: BucketSize = request.bucket or (
            "day"
            if span is None or span <= timedelta(days=90)
            else "week" if span <= timedelta(days=730) else "month"
        )

    def build(self) -> list[TimeBucket]:
        """Return at most 1000 intervals, including known empty calendar gaps."""
        if self.start is None or self.end is None or self.start >= self.end:
            return []
        boundary = self.floor(self.start, self.size)
        result: list[TimeBucket] = []
        while boundary < self.end:
            if len(result) == self.LIMIT:
                raise BrowseError(
                    "More than 1000 time buckets; choose a coarser bucket or narrower dates."
                )
            next_boundary = self.advance(boundary, self.size)
            result.append(
                TimeBucket(
                    start=max(boundary, self.start),
                    end=min(next_boundary, self.end),
                    label=boundary.strftime("%Y-%m" if self.size == "month" else "%Y-%m-%d"),
                    posts=None,
                    comments=None,
                    unclassified=None,
                )
            )
            boundary = next_boundary
        return result

    @staticmethod
    def floor(value: datetime, size: BucketSize) -> datetime:
        """Align days, Monday weeks and calendar months in the already-normalized UTC zone."""
        day = value.replace(hour=0, minute=0, second=0, microsecond=0)
        if size == "week":
            return day - timedelta(days=day.weekday())
        return day.replace(day=1) if size == "month" else day

    @staticmethod
    def advance(value: datetime, size: BucketSize) -> datetime:
        """Advance one calendar unit with an actionable date-overflow outcome."""
        try:
            if size == "month":
                return (
                    value.replace(year=value.year + 1, month=1)
                    if value.month == 12
                    else value.replace(month=value.month + 1)
                )
            return value + timedelta(days=7 if size == "week" else 1)
        except (ValueError, OverflowError) as exc:
            raise BrowseError(
                "Choose a date range ending before the final calendar bucket of year 9999."
            ) from exc
