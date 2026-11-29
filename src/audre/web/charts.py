"""Project bounded numeric aggregates into server-rendered SVG coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from audre.analytics.results import AnalyticsDashboard, DiscussionSummary


@dataclass(frozen=True)
class ChartLine:
    """A labeled series with finite coordinates derived from the adjacent table values."""

    label: str
    css: str
    points: str
    dots: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class ActivityChart:
    """Shared axes and semantic line styles for observed record activity."""

    maximum: int
    first: str
    last: str
    lines: tuple[ChartLine, ...]


@dataclass(frozen=True)
class ChartBar:
    """One distribution range and its exact selected-post count."""

    label: str
    count: int
    width: float
    y: int


class Charts:
    """Keep computation outside templates without emitting trusted HTML or JavaScript."""

    TIME_LABELS = {
        "source_posted": "Source posted",
        "first_published": "First collected (first publication)",
        "content_changed": "Content changed",
    }

    @staticmethod
    def time(value: datetime | None) -> str:
        """Keep exact interval endpoints, including subsecond bounds, visible in data tables."""
        return (
            value.astimezone(UTC).isoformat(sep=" ").replace("+00:00", " UTC")
            if value
            else "Unknown"
        )

    @staticmethod
    def activity(result: AnalyticsDashboard) -> ActivityChart | None:
        """Project every bucket without downsampling or replacing unknown counts with zero."""
        if not result.series:
            return None
        maximum = max(1, max(bucket.records for bucket in result.series))
        values = [("Records", "records", [bucket.records for bucket in result.series])]
        for label, key in (
            ("Posts", "posts"),
            ("Comments incl. replies", "comments"),
            ("Unclassified", "unclassified"),
        ):
            counts = [getattr(bucket, key) for bucket in result.series]
            if all(value is not None for value in counts):
                values.append((label, key, counts))
        lines: list[ChartLine] = []
        for label, css, counts in values:
            points = tuple(
                (
                    round(64 + index * 536 / max(1, len(counts) - 1), 2),
                    round(210 - value * 168 / maximum, 2),
                )
                for index, value in enumerate(counts)
            )
            lines.append(
                ChartLine(
                    label,
                    css,
                    " ".join(f"{x},{y}" for x, y in points),
                    points if len(points) <= 40 else (),
                )
            )
        return ActivityChart(
            maximum,
            result.series[0].start.strftime("%Y-%m-%d"),
            result.series[-1].start.strftime("%Y-%m-%d"),
            tuple(lines),
        )

    @staticmethod
    def distribution(summary: DiscussionSummary) -> list[ChartBar]:
        """Keep zero-post ranges visible in labels while scaling bar widths from actual counts."""
        maximum = max(1, max(bucket.posts for bucket in summary.distribution))
        return [
            ChartBar(
                bucket.label, bucket.posts, round(bucket.posts * 410 / maximum, 2), 30 + index * 44
            )
            for index, bucket in enumerate(summary.distribution)
        ]
