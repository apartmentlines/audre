"""Define explicit, non-prompting database schema commands for CLI and REPL use."""

from __future__ import annotations

from audre.cli.options import CommandParser, CommonOptions


class DatabaseArguments:
    """Keep schema inspection and upgrade separate from installation scaffolding."""

    @staticmethod
    def parser() -> CommandParser:
        """Describe read-only status and explicitly requested migrations."""
        parser = CommandParser(
            description=(
                "Inspect or upgrade the configured database schema without changing configuration files. "
                + "Upgrade never prompts; stop collectors, web/MCP servers and search workers first."
            )
        )
        parser.add_argument(
            "operation",
            choices=("status", "upgrade"),
            help="status lists pending migrations (exit 2 unless current); upgrade applies them without prompting",
        )
        CommonOptions.add(parser)
        return parser
