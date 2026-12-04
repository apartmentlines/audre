"""Translate shared log command arguments into validated selection and refinement contracts."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError
from cmd2 import Choices

from audre.cli.options import CommandParser, CommonOptions, InvocationOptions
from audre.domain.contracts import JsonObject, Outcome
from audre.domain.errors import ConfigurationError, ErrorCategory
from audre.domain.event_queries import LocalEventQuery
from audre.domain.severity import Severity


class LogArguments:
    """Keep initial selection and REPL refinement semantics explicit and consistent."""

    arrays: dict[str, str] = {
        "entity": "entities",
        "profile": "profiles",
        "plan": "plans",
        "step": "steps",
        "site": "sites",
        "operation": "operations",
        "category": "categories",
        "outcome": "outcomes",
    }
    selectors: tuple[str, ...] = (
        "run",
        "attempt",
        "since",
        "until",
        "tail",
        "after_event",
        "cursor",
        "resume",
        "limit",
    )

    @staticmethod
    def tail(value: str) -> int | str:
        """Accept nonnegative counts or the explicit all-history selection."""
        if value == "all":
            return value
        try:
            result = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError("tail must be a nonnegative integer or all") from exc
        if result < 0:
            raise argparse.ArgumentTypeError("tail must be a nonnegative integer or all")
        return result

    @classmethod
    def parser(
        cls,
        *,
        providers: dict[str, Callable[..., Choices]] | None = None,
    ) -> CommandParser:
        """Expose bounded history, blocking follow and interactive view management."""
        providers = providers or {}
        parser = CommandParser(
            description="Read event history or follow committed events; REPL supports stop/refine. JSON emits flushed versioned NDJSON event/checkpoint/notice/end records; repeat filters with saved cursors. Limit controls batch size, not total output."
        )
        parser.add_argument(
            "action",
            nargs="?",
            choices=("show", "stop", "refine"),
            default="show",
            help="View action (default: %(default)s)",
        )
        parser.add_argument(
            "--run", type=UUID, choices_provider=providers.get("run"), help="Select one profile run"
        )
        parser.add_argument(
            "--attempt",
            type=UUID,
            choices_provider=providers.get("attempt"),
            help="Select one plan attempt",
        )
        for flag in cls.arrays:
            choices = (
                tuple(item.value for item in ErrorCategory)
                if flag == "category"
                else tuple(item.value for item in Outcome) if flag == "outcome" else None
            )
            parser.add_argument(
                f"--{flag}",
                action="append",
                help=f"Match {flag}; repeat for alternatives",
                choices_provider=providers.get(flag),
                choices=choices,
            )
        parser.add_argument(
            "--severity",
            choices=("debug", "info", "warning", "warn", "error"),
            help="Minimum severity; defaults to info",
        )
        parser.add_argument(
            "--since", type=datetime.fromisoformat, help="Inclusive aware event timestamp"
        )
        parser.add_argument(
            "--until",
            type=datetime.fromisoformat,
            help="Exclusive aware event timestamp; finite queries only",
        )
        parser.add_argument(
            "--tail",
            type=cls.tail,
            help="Latest N matching events, or all; defaults to 50 without a time bound",
        )
        parser.add_argument(
            "--follow",
            action="store_true",
            help="Follow new commits; background view in the interactive REPL",
        )
        parser.add_argument(
            "--after-event", type=int, help="Start after this local numeric event ID"
        )
        parser.add_argument("--cursor", help="Continue a finite snapshot page")
        parser.add_argument("--resume", help="Continue after a saved stream cursor")
        parser.add_argument("--limit", type=int, help="Batch size, 1–500; defaults to 50")
        parser.add_argument(
            "--clear-filter",
            action="append",
            choices=tuple(cls.arrays),
            default=[],
            help="Remove a filter during refine; repeat for several",
        )
        CommonOptions.add(parser)
        return parser

    @classmethod
    def query(cls, args: argparse.Namespace, options: InvocationOptions) -> LocalEventQuery:
        """Construct an initial view without leaking rejected values in errors."""
        if args.clear_filter:
            raise ConfigurationError("clear-filter is only valid with logs refine")
        severity = cls.severity(args.severity, options.debug)
        values = {plural: getattr(args, singular) or [] for singular, plural in cls.arrays.items()}
        values.update(
            {
                "run_id": args.run,
                "attempt_id": args.attempt,
                "severity": severity,
                "since": args.since,
                "until": args.until,
                "tail": args.tail,
                "follow": args.follow,
                "after_event_id": args.after_event,
                "cursor": args.cursor,
                "resume": args.resume,
                "page_size": 50 if args.limit is None else args.limit,
            }
        )
        try:
            return LocalEventQuery.model_validate(values)
        except ValidationError as exc:
            raise ConfigurationError("Invalid event filters or selection; see logs --help") from exc

    @staticmethod
    def severity(value: str | None, debug: bool) -> str:
        """Treat debug as display selection, never as a recording-policy change."""
        if debug and value is not None and Severity(value) != Severity.DEBUG:
            raise ConfigurationError("debug conflicts with the explicit severity threshold")
        return "debug" if debug else Severity(value or "info").value

    @classmethod
    def refinement(cls, args: argparse.Namespace) -> tuple[JsonObject, set[str]]:
        """Overlay only explicitly supplied mutable filters on the active view."""
        if any(getattr(args, name) is not None for name in cls.selectors) or args.follow:
            raise ConfigurationError(
                "Refine changes filters only; start another follow to change the run or starting position"
            )
        if (
            any(
                getattr(args, f"{name}_dir") is not None
                for name in ("config", "data", "state", "cache")
            )
            or args.env_file is not None
        ):
            raise ConfigurationError("Refine uses the active view's installation")
        updates: JsonObject = {
            plural: getattr(args, singular)
            for singular, plural in cls.arrays.items()
            if getattr(args, singular) is not None
        }
        if args.severity is not None or args.debug:
            updates["severity"] = cls.severity(args.severity, bool(args.debug))
        clear = {cls.arrays[name] for name in args.clear_filter}
        if set(updates) & clear:
            raise ConfigurationError("Cannot set and clear the same filter")
        return updates, clear
