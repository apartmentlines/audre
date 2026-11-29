"""Define shared cmd2/argparse grammars and context-sensitive value completion."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from cmd2 import Choices

from audre.cli.options import CommandParser, CommonOptions
from audre.cli.log_arguments import LogArguments

if TYPE_CHECKING:
    from audre.cli.shell import AudreShell


def profile_choices(app: AudreShell, arg_tokens: dict[str, list[str]]) -> Choices:
    """Complete profiles from the command's selected configuration directory."""
    return app.completion_names("profiles", arg_tokens)


def entity_choices(app: AudreShell, arg_tokens: dict[str, list[str]]) -> Choices:
    """Complete configured entity names before any collection has run."""
    return app.completion_names("entities", arg_tokens)


def user_choices(app: AudreShell, arg_tokens: dict[str, list[str]]) -> Choices:
    """Complete current local accounts without exposing credential material."""
    return app.completion_names("users", arg_tokens)


def profile_parser() -> CommandParser:
    """Describe validation and runtime overrides using one source of profile options."""
    parser = CommandParser(description="Validate or run the selected profile")
    parser.add_argument("profile", choices_provider=profile_choices, help="Configured profile name")
    parser.add_argument(
        "--headed", action="store_true", help="Use visible browsers for this invocation"
    )
    parser.add_argument("--pacing", choices=("human", "fast"), help="Override browser pacing")
    parser.add_argument(
        "--execution-mode", choices=("sequential", "parallel"), help="Override plan scheduling"
    )
    CommonOptions.add(parser)
    return parser


def status_parser() -> CommandParser:
    """Describe current execution filters separately from event history selection."""
    parser = CommandParser(
        description="Inspect current execution state; time bounds apply to run start"
    )
    parser.add_argument("--run", type=UUID, help="Profile run ID")
    parser.add_argument("--attempt", type=UUID, help="Plan attempt ID")
    parser.add_argument(
        "--entity",
        action="append",
        default=[],
        choices_provider=entity_choices,
        help="Filter by entity; repeat for several",
    )
    parser.add_argument("--profile", action="append", default=[], choices_provider=profile_choices)
    for name in ("plan", "site", "outcome"):
        parser.add_argument(f"--{name}", action="append", default=[])
    parser.add_argument(
        "--since", type=datetime.fromisoformat, help="Inclusive ISO timestamp with timezone"
    )
    parser.add_argument(
        "--until", type=datetime.fromisoformat, help="Exclusive ISO timestamp with timezone"
    )
    parser.add_argument(
        "--limit", type=int, default=50, help="Maximum page size (default: %(default)s)"
    )
    CommonOptions.add(parser)
    return parser


def logs_parser() -> CommandParser:
    """Build event inspection arguments through cmd2's zero-argument parser factory."""
    return LogArguments.parser(entity_provider=entity_choices, profile_provider=profile_choices)


def export_parser() -> CommandParser:
    """Expose local export without accepting arbitrary source directories or credentials."""
    parser = CommandParser(description="Export a private local diagnostic bundle")
    subcommands = parser.add_subparsers(dest="operation", required=True)
    export = subcommands.add_parser("export", help="Bundle one run's summary, logs and evidence")
    export.add_argument("run_id", type=UUID)
    CommonOptions.add(export)
    return parser


def mcp_parser() -> CommandParser:
    """Serve observation tools with OAuth or explicit loopback-only development access."""
    parser = CommandParser(description="Serve read-only MCP independently of collection")
    subcommands = parser.add_subparsers(dest="operation", required=True)
    serve = subcommands.add_parser("serve", help="Run the MCP listener in the foreground")
    serve.add_argument(
        "--no-auth",
        action="store_true",
        help="Local development only: require a loopback IP and allow all local read access",
    )
    CommonOptions.add(serve)
    return parser


def web_parser() -> CommandParser:
    """Serve the local data reader with the shared direct and shell command grammar."""
    parser = CommandParser(description="Browse collected data locally without running collection")
    subcommands = parser.add_subparsers(dest="operation", required=True)
    serve = subcommands.add_parser("serve", help="Run the local web listener in the foreground")
    CommonOptions.add(serve)
    return parser


def users_parser() -> CommandParser:
    """Keep passwords off the argument grammar and require explicit automated confirmation."""
    parser = CommandParser(description="Administer local users and entity grants")
    subcommands = parser.add_subparsers(dest="operation", required=True)
    for name in ("add", "list", "passwd", "delete", "grant", "revoke"):
        command = subcommands.add_parser(name, help=f"{name.capitalize()} local account access")
        if name != "list":
            command.add_argument(
                "username", choices_provider=user_choices if name != "add" else None
            )
        if name in {"grant", "revoke"}:
            command.add_argument("entity", choices_provider=entity_choices)
        if name in {"add", "passwd"}:
            command.add_argument(
                "--password-stdin",
                action="store_true",
                help="Read one password line from redirected standard input",
            )
        if name == "delete":
            command.add_argument(
                "--yes", action="store_true", help="Confirm deletion without a prompt"
            )
        CommonOptions.add(command)
    return parser
