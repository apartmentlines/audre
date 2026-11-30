"""Expose bounded local record queries through the shared command shell."""

from __future__ import annotations

import argparse
from datetime import datetime
from uuid import UUID

from pydantic import ValidationError

from audre.cli.options import CommandParser, CommonOptions
from audre.cli.parsers import (
    historical_entity_choices,
    historical_profile_choices,
    plan_choices,
    run_choices,
)
from audre.domain.errors import ConfigurationError
from audre.domain.queries import RecordQuery


class RecordArguments:
    """Translate CLI selections into the existing record query contract."""

    @staticmethod
    def parser() -> CommandParser:
        """Describe one page of published records and its continuation cursor."""
        parser = CommandParser(description="Read one page of published records with current values")
        parser.add_argument("--run", type=UUID, choices_provider=run_choices)
        parser.add_argument(
            "--entity", action="append", default=[], choices_provider=historical_entity_choices
        )
        parser.add_argument("--profile", choices_provider=historical_profile_choices)
        parser.add_argument("--plan", choices_provider=plan_choices)
        parser.add_argument(
            "--record-id",
            type=int,
            action="append",
            default=[],
            help="Stored record ID; repeat for several",
        )
        parser.add_argument(
            "--since", type=datetime.fromisoformat, help="Inclusive ISO timestamp with timezone"
        )
        parser.add_argument(
            "--until", type=datetime.fromisoformat, help="Exclusive ISO timestamp with timezone"
        )
        parser.add_argument(
            "--time-field",
            choices=("source_posted", "first_published", "content_changed"),
            default="first_published",
            help="Timestamp to filter (default: %(default)s)",
        )
        parser.add_argument(
            "--mode",
            choices=("new_only", "new_in_context"),
            default="new_only",
            help="Return matches alone or with ancestors (default: %(default)s)",
        )
        parser.add_argument(
            "--after-publication",
            type=int,
            default=0,
            help="Completed sweep boundary for incremental reads (default: %(default)s)",
        )
        parser.add_argument("--cursor", help="Next page cursor; repeat the same selection")
        parser.add_argument(
            "--limit", type=int, default=50, help="Maximum matches, 1–500 (default: %(default)s)"
        )
        parser.add_argument(
            "--no-pager", action="store_true", help="Print directly without a terminal pager"
        )
        parser.add_argument(
            "--max-response-records",
            type=int,
            default=2000,
            help="Record bound including ancestors (default: %(default)s)",
        )
        parser.add_argument(
            "--max-response-bytes",
            type=int,
            default=4_000_000,
            help="Complete page byte bound (default: %(default)s)",
        )
        CommonOptions.add(parser)
        return parser

    @staticmethod
    def query(args: argparse.Namespace) -> RecordQuery:
        """Validate filters while keeping rejected values out of error messages."""
        try:
            return RecordQuery(
                run_id=args.run,
                entities=args.entity,
                profile=args.profile,
                plan=args.plan,
                record_ids=args.record_id,
                since=args.since,
                until=args.until,
                time_field=args.time_field,
                mode=args.mode,
                after_publication=args.after_publication,
                cursor=args.cursor,
                page_size=args.limit,
                max_response_records=args.max_response_records,
                max_response_bytes=args.max_response_bytes,
            )
        except ValidationError as exc:
            fields = ", ".join(
                ".".join(str(part) for part in error["loc"]) or "interval"
                for error in exc.errors(include_input=False, include_url=False)
            )
            raise ConfigurationError(
                f"Invalid record filters ({fields}); see help records"
            ) from exc
