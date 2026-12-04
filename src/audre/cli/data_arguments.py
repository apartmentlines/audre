"""Define shared data-management commands and stored-scope completion."""

from __future__ import annotations

from cmd2 import Choices, Completions

from audre.cli.options import CommandParser, CommonOptions
from audre.cli.completion_provider import CompletionProvider


def stored_entity_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer stored namespaces even after configuration and diagnostics are removed."""
    return app.completion_names("data_entities", arg_tokens, historical=True)


def stored_target_choices(app: CompletionProvider, arg_tokens: dict[str, list[str]]) -> Choices:
    """Offer canonical targets within the selected stored entity."""
    return app.completion_names("data_targets", arg_tokens, historical=True)


def stored_target_completion(
    app: CompletionProvider,
    text: str,
    line: str,
    begidx: int,
    endidx: int,
    arg_tokens: dict[str, list[str]],
) -> Completions:
    """Replace a matched name or URL fragment with its canonical stored target."""
    del begidx, endidx, line, text
    return Completions(items=list(stored_target_choices(app, arg_tokens)), is_sorted=True)


class DataArguments:
    """Expose inspection and confirmed clearing through one CLI/REPL grammar."""

    @staticmethod
    def parser() -> CommandParser:
        """Attach common options and completion to every data operation."""
        parser = CommandParser(description="Inspect and clear stored entity data")
        operations = parser.add_subparsers(dest="operation", required=True)
        listing = operations.add_parser("list", help="List stored entities and record counts")
        CommonOptions.add(listing)
        for operation in ("show", "clear"):
            command = operations.add_parser(
                operation,
                help=(
                    "Show counts, target metadata and timestamps"
                    if operation == "show"
                    else "Preview, confirm and delete collected data"
                ),
            )
            command.add_argument(
                "entity", choices_provider=stored_entity_choices, help="Stored entity name"
            )
            command.add_argument(
                "--target",
                completer=stored_target_completion,
                help="Exact stored target or requested alias; Tab matches names or URLs (omit for the whole entity)",
            )
            if operation == "clear":
                command.add_argument(
                    "--yes", action="store_true", help="Confirm deletion without prompting"
                )
            CommonOptions.add(command)
        return parser
