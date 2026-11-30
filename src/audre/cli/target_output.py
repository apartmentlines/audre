"""Format target metadata for terminal reading without hiding unavailable values."""

from __future__ import annotations

from collections.abc import Iterator

from audre.domain.target_views import TargetInfo


class TargetOutput:
    """Share concise list and complete detail rendering between CLI and REPL."""

    @staticmethod
    def detail(info: TargetInfo) -> Iterator[str]:
        """Label each source value and its observation time explicitly."""
        for label, value in (
            ("Site", info.site),
            ("Name", info.name),
            ("Description", info.description),
            ("Community created", info.source_created_at),
            (info.count_label, info.member_count),
            ("Count observed", info.member_count_observed_at),
            ("Metadata first observed", info.first_observed_at),
            ("Metadata last observed", info.last_observed_at),
        ):
            yield f"{label}: {'Not available' if value is None else value if value != '' else '(empty)'}"

    @staticmethod
    def listing(targets: list[TargetInfo]) -> Iterator[str]:
        """Retain identifiers alongside names for unambiguous target selection."""
        if not targets:
            yield "No matching targets."
        for info in targets:
            count = str(info.member_count) if info.member_count is not None else "Not available"
            yield f"{info.name or info.target} · {info.site or 'Site unavailable'}"
            yield f"  Target: {info.target}"
            yield f"  {info.count_label}: {count} · Metadata observed: {info.last_observed_at or 'Not available'}"
