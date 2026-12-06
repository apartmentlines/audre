"""Define shared cmd2/argparse grammars and context-sensitive value completion."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from cmd2 import Choices

from audre.cli.options import CommandParser, CommonOptions
from audre.cli.log_arguments import LogArguments
from audre.cli.diagnostic_arguments import DiagnosticArguments
from audre.domain.contracts import Outcome
from audre.cli.completion_provider import CompletionProvider


def profile_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Complete profiles from the command's selected configuration directory."""
    return app.completion_names("profiles", arg_tokens)


def entity_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Complete configured entity names before any collection has run."""
    return app.completion_names("entities", arg_tokens)


def user_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Complete current local accounts without exposing credential material."""
    return app.completion_names("users", arg_tokens)


def historical_profile_choices(
    app: CompletionProvider, arg_tokens: dict[str, list[str]]
) -> Choices:
    """Include retained profiles in observation commands."""
    return app.completion_names("profiles", arg_tokens, historical=True)


def historical_entity_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Include retained entities in observation commands."""
    return app.completion_names("entities", arg_tokens, historical=True)


def plan_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Complete plans selected by configuration or retained execution."""
    return app.completion_names("plans", arg_tokens, historical=True)


def configured_plan_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer only plans available in the selected configuration."""
    return app.completion_names("plans", arg_tokens)


def target_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer exact targets within the selected profile and plans."""
    return app.completion_names("targets", arg_tokens)


def site_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer registered login sites independently of configured collection plans."""
    del arg_tokens
    return app.completion_names("sites", {})


def historical_site_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Complete sites narrowed by the selected execution filters."""
    return app.completion_names("sites", arg_tokens, historical=True)


def run_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer recent run IDs annotated with profile, outcome and start time."""
    return app.completion_names("runs", arg_tokens, historical=True)


def attempt_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer recent attempts narrowed to the selected run and filters."""
    return app.completion_names("attempts", arg_tokens, historical=True)


def step_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer configured and recorded step IDs."""
    return app.completion_names("steps", arg_tokens, historical=True)


def operation_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer recent recorded operation names."""
    return app.completion_names("operations", arg_tokens, historical=True)


def profile_parser() -> CommandParser:
    """Describe validation and runtime overrides using one source of profile options."""
    parser = CommandParser(description="Run the selected profile and its selected plans")
    parser.add_argument("profile", choices_provider=profile_choices, help="Configured profile name")
    parser.add_argument(
        "--plan",
        action="append",
        default=[],
        choices_provider=configured_plan_choices,
        help="Select a plan within the profile; repeat for several",
    )
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        choices_provider=target_choices,
        help="Select an exact configured target within selected plans; repeat for several",
    )
    parser.add_argument(
        "--headed", action="store_true", help="Use visible browsers for this invocation"
    )
    parser.add_argument("--pacing", choices=("human", "fast"), help="Override browser pacing")
    parser.add_argument(
        "--execution-mode", choices=("sequential", "parallel"), help="Override plan scheduling"
    )
    CommonOptions.add(parser)
    return parser


def validate_parser() -> CommandParser:
    """Share overrides while describing preflight independently of execution."""
    parser = profile_parser()
    parser.description = (
        "Validate the selected profile and its selected plans without executing them. "
        + "Overrides select the invocation to validate. Session and service availability are not tested."
    )
    return parser


def edit_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Discover editable user files even when application TOML is invalid."""
    return app.edit_choices(arg_tokens)


def edit_parser() -> CommandParser:
    """Open only files belonging to the selected Audre installation."""
    parser = CommandParser(description="Edit an Audre user configuration file")
    parser.add_argument(
        "file",
        choices_provider=edit_choices,
        help="audre.toml, profiles/NAME.toml, plans/NAME.toml, entities/NAME.toml, .env or .env.example",
    )
    parser.add_argument(
        "--editor",
        help="Editor command with arguments; overrides VISUAL and EDITOR (e.g. 'code --wait')",
    )
    CommonOptions.add(parser)
    return parser


def config_parser() -> CommandParser:
    """Inspect configuration with the same grammar in the CLI and REPL."""
    parser = CommandParser(description="List configuration or show one item's resolved settings")
    groups = parser.add_subparsers(dest="group", required=True)
    for group, provider in (
        ("sites", site_choices),
        ("profiles", profile_choices),
        ("entities", entity_choices),
        ("plans", configured_plan_choices),
        ("settings", None),
    ):
        command = groups.add_parser(group, help=f"Inspect {group}")
        command.add_argument(
            "name",
            nargs="?",
            choices_provider=provider,
            help="Item name (omit to list all); for settings, an audre.toml section",
        )
        CommonOptions.add(command)
    return parser


def history_parser() -> CommandParser:
    """Keep history inspection independent of script execution."""
    parser = CommandParser(description="Show command history; use arrow keys to recall a command")
    parser.add_argument("--clear", action="store_true", help="Clear saved and current history")
    return parser


def status_parser() -> CommandParser:
    """Describe current execution filters separately from event history selection."""
    parser = CommandParser(
        description="Inspect current execution state; time bounds apply to run start"
    )
    parser.add_argument(
        "--run", type=UUID, choices_provider=run_choices, help="Profile run ID; shows details"
    )
    parser.add_argument(
        "--attempt",
        type=UUID,
        choices_provider=attempt_choices,
        help="Plan attempt ID; shows details",
    )
    parser.add_argument(
        "--entity",
        action="append",
        default=[],
        choices_provider=historical_entity_choices,
        help="Filter by entity; repeat for several",
    )
    parser.add_argument(
        "--profile", action="append", default=[], choices_provider=historical_profile_choices
    )
    parser.add_argument("--plan", action="append", default=[], choices_provider=plan_choices)
    parser.add_argument(
        "--site", action="append", default=[], choices_provider=historical_site_choices
    )
    parser.add_argument(
        "--outcome", action="append", default=[], choices=tuple(item.value for item in Outcome)
    )
    parser.add_argument(
        "--since", type=datetime.fromisoformat, help="Inclusive ISO timestamp with timezone"
    )
    parser.add_argument(
        "--until", type=datetime.fromisoformat, help="Exclusive ISO timestamp with timezone"
    )
    parser.add_argument(
        "--limit", type=int, default=10, help="Maximum runs, 1–500 (default: %(default)s)"
    )
    parser.add_argument(
        "--no-pager", action="store_true", help="Print directly without a terminal pager"
    )
    CommonOptions.add(parser)
    return parser


def logs_parser() -> CommandParser:
    """Build event inspection arguments through cmd2's zero-argument parser factory."""
    return LogArguments.parser(
        providers={
            "entity": historical_entity_choices,
            "profile": historical_profile_choices,
            "plan": plan_choices,
            "site": historical_site_choices,
            "step": step_choices,
            "operation": operation_choices,
            "run": run_choices,
            "attempt": attempt_choices,
        }
    )


def export_parser() -> CommandParser:
    """Expose local diagnostic exports and collection-exclusive cleanup."""
    parser = CommandParser(description="Export diagnostic evidence or clean up expired diagnostics")
    subcommands = parser.add_subparsers(dest="action", required=True)
    export = subcommands.add_parser("export", help="Bundle one run's summary, logs and evidence")
    export.add_argument("run_id", type=UUID, choices_provider=run_choices)
    CommonOptions.add(export)
    cleanup = subcommands.add_parser(
        "cleanup",
        help="Preview and delete expired diagnostics while idle",
        description=(
            "Delete expired diagnostics only when no collections are active. "
            + "SQLite VACUUM runs after deletion, before collections can resume. "
            + "Retention settings supply the default durations."
        ),
    )
    cleanup.add_argument(
        "--keep-run",
        type=UUID,
        action="append",
        default=[],
        choices_provider=run_choices,
        help="Preserve this run and its evidence; repeat for additional runs",
    )
    DiagnosticArguments.cleanup(cleanup)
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
