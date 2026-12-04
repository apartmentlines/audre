"""Project bounded numeric aggregates into server-rendered SVG coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from audre.analytics.results import AnalyticsDashboard, DiscussionSummary
from audre.domain.target_views import MembershipPage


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

    TIME_LABELS: dict[str, str] = {
        "source_posted": "Source posted",
        "first_published": "First collected (first publication)",
        "content_changed": "Content changed",
    }

    @staticmethod
    def membership(page: MembershipPage) -> ActivityChart | None:
        """Plot actual elapsed time and break lines at explicitly unavailable observations."""
        observations = list(reversed(page.observations))
        known = [point.member_count for point in observations if point.member_count is not None]
        if not known:
            return None
        first, last = observations[0].observed_at, observations[-1].observed_at
        span = (last - first).total_seconds()
        maximum = max(1, max(known))
        segments: list[list[tuple[float, float]]] = [[]]
        for point in observations:
            if point.member_count is None:
                if segments[-1]:
                    segments.append([])
                continue
            x = 64 + (point.observed_at - first).total_seconds() * 536 / span if span else 332
            y = 210 - point.member_count * 168 / maximum
            segments[-1].append((round(x, 2), round(y, 2)))
        return ActivityChart(
            maximum,
            Charts.time(first),
            Charts.time(last),
            tuple(
                ChartLine(
                    "Membership", "records", " ".join(f"{x},{y}" for x, y in points), tuple(points)
                )
                for points in segments
                if points
            ),
        )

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
