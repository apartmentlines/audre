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
        """Require explicit approval to replace destination data and prepare its schema."""
        parser = CommandParser(
            description=(
                "Import an AUDRE backup, optionally replacing all destination database data. "
                "Stop destination services first; schema is created or upgraded after confirmation."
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
            help="Confirm an empty-destination import without prompting; does not approve deletion",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Confirm import and deletion of ALL existing destination database data without prompting",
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
        replacement = (
            "WARNING: ALL existing destination database data will be deleted, including accounts "
            + "and diagnostic history, even for a data-only archive. Back up the destination first.\n"
            if preview.existing.populated
            else ""
        )
        migration = (
            "Destination schema will be upgraded. Deletion and migrations may remain if import fails.\n"
            if preview.existing.revision is not None
            and preview.existing.revision != preview.manifest.schema_revision
            else ""
        )
        return (
            f"Archive: {preview.path}\nDestination: {preview.destination}\n"
            f"Scope: {preview.manifest.scope}; created: {preview.manifest.created_at}\n"
            f"Contents: {counts}\n"
            f"{replacement}{migration}"
            "Destination services must be stopped. "
            "Search will be rebuilt if enabled."
        )
