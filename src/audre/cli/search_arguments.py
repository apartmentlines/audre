"""Define shared CLI and REPL index management without interactive search queries."""

from __future__ import annotations

from audre.cli.options import CommandParser, CommonOptions


class SearchArguments:
    """Expose only explicit synchronization, clearing and status inspection."""

    @staticmethod
    def parser() -> CommandParser:
        """Use the application's shared flags and confirmation conventions."""
        parser = CommandParser(description="Manage the optional Meilisearch index")
        operations = parser.add_subparsers(dest="operation", required=True)
        for name, help_text in (
            ("sync", "Reconcile missing, changed, pending and deleted content"),
            ("clear", "Clear this installation's search index, retaining collected data"),
            ("status", "Show local indexing coverage and live server statistics"),
        ):
            command = operations.add_parser(name, help=help_text)
            if name == "clear":
                command.add_argument(
                    "--yes", action="store_true", help="Confirm index clearing without prompting"
                )
            CommonOptions.add(command)
        return parser
