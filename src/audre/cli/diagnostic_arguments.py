"""Parse retention durations and present diagnostic cleanup previews and results."""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterator
from datetime import timedelta

from audre.cli.options import CommandParser, CommonOptions
from audre.diagnostics.cleanup import CleanupPreview


class DiagnosticArguments:
    """Keep cleanup options shared by direct commands and the REPL."""

    @staticmethod
    def duration(value: str) -> timedelta:
        """Accept positive whole hours or days without ambiguous calendar cutoffs."""
        match = re.fullmatch(r"([1-9][0-9]*)(h|d)", value)
        if match is None:
            raise argparse.ArgumentTypeError("Use a positive duration such as 1h, 1d, or 7d")
        try:
            return timedelta(hours=int(match[1]) * (24 if match[2] == "d" else 1))
        except (OverflowError, ValueError) as exc:
            raise argparse.ArgumentTypeError("Retention duration is too large") from exc

    @classmethod
    def cleanup(cls, parser: CommandParser) -> None:
        """Expose invocation-only overrides; omitted durations use installation settings."""
        for name, default in (("events", 7), ("summaries", 30), ("artifacts", 7)):
            parser.add_argument(
                f"--keep-{name}",
                type=cls.duration,
                metavar="DURATION",
                help=f"Keep {name} for this duration (e.g. 1h or 7d); configured default: {default} days unless overridden",
            )
        parser.add_argument(
            "--include-exports", action="store_true", help="Also expire old diagnostic ZIP exports"
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Preview without deleting anything"
        )
        parser.add_argument(
            "--yes", action="store_true", help="Confirm the displayed cleanup scope"
        )
        CommonOptions.add(parser)

    @staticmethod
    def summary(preview: CleanupPreview) -> Iterator[str]:
        """Show effective cutoffs, protected histories, row counts, and actual file bytes."""
        for label, cutoff in (
            ("Events", preview.event_cutoff),
            ("Run summaries", preview.summary_cutoff),
            ("Artifacts", preview.artifact_cutoff),
        ):
            boundary = cutoff.astimezone().isoformat() if cutoff else "disabled"
            yield f"{label}: expire before {boundary}"
        yield (
            "Run-associated retention uses completion time; "
            "the latest completed run per current profile is preserved."
        )
        for run in preview.protected_runs:
            yield f"Preserve {run.profile} / {run.id}: {', '.join(run.reasons)}"
        counts = preview.counts
        yield (
            f"Delete {counts.events} events, {counts.event_entities} event associations, "
            f"{counts.runs} run summaries, and {counts.attempts} attempt summaries."
        )
        yield (
            f"Expire {counts.artifacts} artifacts; remove {counts.artifact_files} files "
            f"({counts.artifact_bytes} bytes) and {counts.artifact_metadata} obsolete metadata rows."
        )
        if not preview.include_exports:
            yield "Diagnostic ZIP exports are preserved."
        if preview.compaction is not None:
            yield (
                "SQLite VACUUM will run after deletion, with collections still locked out. "
                + "It may need up to twice the database size in free disk space."
            )
        yield "Collected data, publication history, checkpoints, and browser sessions are preserved."

    @staticmethod
    def completed(result: CleanupPreview) -> Iterator[str]:
        """Report actual deletions and compaction without repeating the retention policy."""
        counts = result.counts
        deleted = [
            f"{count:,} {singular if count == 1 else plural}"
            for count, singular, plural in (
                (counts.events, "event", "events"),
                (counts.runs, "run summary", "run summaries"),
                (counts.attempts, "attempt summary", "attempt summaries"),
            )
            if count
        ]
        yield f"Deleted {', '.join(deleted)}." if deleted else "No diagnostic rows deleted."
        if counts.artifacts or counts.artifact_files or counts.artifact_metadata:
            yield (
                f"Artifacts expired: {counts.artifacts:,}; files removed: "
                f"{counts.artifact_files:,} ({counts.artifact_bytes:,} bytes); "
                f"obsolete metadata rows removed: {counts.artifact_metadata:,}."
            )
        else:
            yield "No artifacts removed."
        if result.compaction is not None:
            if result.compaction.error:
                yield result.compaction.error
            elif result.compaction.after_bytes is not None:
                reclaimed = result.compaction.before_bytes - result.compaction.after_bytes
                yield f"Database compacted; reclaimed {reclaimed / 1_048_576:,.1f} MiB."
