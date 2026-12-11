"""Define shared backup and confirmed-import CLI/REPL arguments."""

from __future__ import annotations

from pathlib import Path

from cmd2 import Cmd

from audre.cli.options import CommandParser, CommonOptions
from audre.storage.restore import ImportPreview


class ArchiveArguments:
    """Keep archive filenames and approval behavior consistent across both interfaces."""

    @staticmethod
    def backup() -> CommandParser:
        """Describe portable data backups and explicit full-database exports."""
        parser = CommandParser(
            description=(
                "Back up retrieved data, history, schemas and provenance to a portable tar.gz archive"
            )
        )
        parser.add_argument(
            "output",
            nargs="?",
            type=Path,
            completer=Cmd.path_complete,
            help="Exact output filename; default: YYYYMMDDTHHMMSS-audre-backup.tar.gz in cwd (local time)",
        )
        parser.add_argument(
            "--full",
            action="store_true",
            help="Include all AUDRE database tables, including accounts and diagnostics",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Atomically replace an existing archive after successful export",
        )
        CommonOptions.add(parser)
        return parser

    @staticmethod
    def restore() -> CommandParser:
        """Require an empty compatible destination and explicit confirmation."""
        parser = CommandParser(
            description=(
                "Import an AUDRE backup into an empty database with a matching schema revision. "
                "Stop destination services first; missing schema is created after confirmation."
            )
        )
        parser.add_argument(
            "archive",
            type=Path,
            completer=Cmd.path_complete,
            help="Backup archive to validate and restore",
        )
        parser.add_argument(
            "--yes",
            action="store_true",
            help="Confirm the import without prompting; required noninteractively",
        )
        CommonOptions.add(parser)
        return parser

    @staticmethod
    def preview(preview: ImportPreview) -> str:
        """Explain the validated operation before the user commits to it."""
        counts = (
            ", ".join(
                f"{table.rows} {name}"
                for name, table in preview.manifest.tables.items()
                if table.rows
            )
            or "0 rows"
        )
        return (
            f"Archive: {preview.path}\nDestination: {preview.destination}\n"
            f"Scope: {preview.manifest.scope}; created: {preview.manifest.created_at}\n"
            f"Contents: {counts}\n"
            "Import into the empty destination; destination services must be stopped. "
            "Search will be rebuilt if enabled."
        )
