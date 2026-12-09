"""Render a scrolling event feed while retaining ordinary, contextual log records."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import logging
import os
import re
import sys
from typing import Any, ClassVar, TextIO, override

from rich.console import Console
from rich.text import Text


class Feed:
    """Attach presentation fields to log records without changing their plain-text meaning."""

    @staticmethod
    def duration(seconds: float) -> str:
        """Format elapsed or remaining time without claiming fractional-second precision."""
        minutes, seconds = divmod(max(0, int(seconds)), 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}h {minutes:02d}m {seconds:02d}s"
        return f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"

    @classmethod
    def retry(cls, deadline: datetime) -> str:
        """Show a countdown and an unambiguous local retry time, including its date."""
        remaining = (deadline - datetime.now(deadline.tzinfo)).total_seconds()
        return (
            f"retry in {cls.duration(remaining)} · "
            + f"at {deadline.astimezone():%Y-%m-%d %H:%M:%S %Z}"
        )

    @classmethod
    def activity(cls, event: dict[str, Any] | None) -> str:
        """Describe recorded work with observation counts and explicit freshness."""
        if not event:
            return "no recorded activity yet"
        parts = [event["message"]]
        details = event.get("details") or {}
        if details.get("pass"):
            parts.append(f"pass: {details['pass']}")
        if details.get("count_scope") == "target_observed":
            counts = [
                f"{details[key]:,} {key}"
                for key in ("records", "posts", "comments", "replies")
                if isinstance(details.get(key), int)
            ]
            if counts:
                parts.append("observed " + ", ".join(counts))
        if event.get("occurred_at"):
            age = (datetime.now(UTC) - datetime.fromisoformat(event["occurred_at"])).total_seconds()
            parts.append(f"updated {cls.duration(age)} ago")
        return " · ".join(parts)

    @staticmethod
    def event(
        state: str,
        message: str,
        *,
        profile: str = "",
        plan: str = "",
        details: str = "",
        level: int = logging.INFO,
        exc_info: bool = False,
    ) -> None:
        """Log one atomic event with optional indented detail and profile/plan context."""
        context = " / ".join(part for part in (profile, plan) if part) or "supervisor"
        plain = f"{context}: {state}: {message}"
        if details:
            plain += "\n    " + details.replace("\n", "\n    ")
        logging.log(
            level,
            plain,
            exc_info=exc_info,
            extra={"feed": (profile, plan, state, message, details)},
        )


class FeedHandler(logging.Handler):
    """Print literal, wrapping Rich text; serialize whole events through the logging lock."""

    profile_palette: ClassVar[tuple[str, ...]] = (
        "#AF87FF",
        "#FF87D7",
        "#FFAF87",
        "#AFAFFF",
        "#87D7AF",
        "#D7AF87",
    )
    colors: ClassVar[dict[str, str]] = {
        "RUNNING": "bold blue",
        "READY": "bold blue",
        "REPAIR": "bold cyan",
        "FIXED": "bold green",
        "HEALTHY": "bold green",
        "VERIFIED": "bold green",
        "COMPLETE": "bold green",
        "WAITING": "bold yellow",
        "RETRY": "bold yellow",
        "WARNING": "bold yellow",
        "STOPPING": "bold yellow",
        "CANCELLED": "bold yellow",
        "STOPPED": "bold red",
        "ERROR": "bold red",
        "DEBUG": "dim",
    }
    ansi: ClassVar[re.Pattern[str]] = re.compile(
        r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))"
    )

    def __init__(self, *, debug: bool = False, stream: TextIO | None = None) -> None:
        super().__init__()
        self.debug: bool = debug
        self.profile_colors: dict[str, str] = {}
        self.console: Console = Console(
            file=stream,
            stderr=stream is None,
            no_color="NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb",
            force_terminal=(
                (stream if stream is not None else sys.stderr).isatty()
                and "NO_COLOR" not in os.environ
                and os.environ.get("TERM") != "dumb"
            ),
            markup=False,
            highlight=False,
        )

    def set_profiles(self, profiles: Sequence[str]) -> None:
        """Assign accents from invocation order before concurrent workers emit events."""
        self.profile_colors = {
            name: self.profile_palette[index % len(self.profile_palette)]
            for index, name in enumerate(profiles)
        }

    @classmethod
    def clean(cls, value: str) -> str:
        """Keep external messages from controlling the terminal or hiding line context."""
        value = cls.ansi.sub("", value)
        return "".join(
            (
                character
                if character == "\n" or (character.isprintable() and character != "\x7f")
                else f"\\x{ord(character):02x}"
            )
            for character in value
        )

    @override
    def emit(self, record: logging.LogRecord) -> None:
        """Render one record, reserving traceback detail for debug terminal output."""
        try:
            profile, plan, state, message, details = getattr(
                record, "feed", ("", "", record.levelname, record.getMessage(), "")
            )
            line = Text(datetime.fromtimestamp(record.created).astimezone().strftime("%H:%M:%S"))
            line.stylize("dim")
            line.append("  ")
            if profile:
                style = f"bold {self.profile_colors.get(profile, '')}".strip()
                line.append(self.clean(profile).replace("\n", " "), style=style)
            if plan:
                if profile:
                    line.append(" / ")
                line.append(self.clean(plan).replace("\n", " "))
            if not profile and not plan:
                line.append("supervisor", style="bold")
            line.append("  ")
            line.append(f"{state:9} ", style=self.colors.get(state, ""))
            line.append(self.clean(message))
            if details:
                line.append("\n" + self.clean(details), style="dim")
            if self.debug and record.exc_info:
                line.append("\n" + self.clean(logging.Formatter().formatException(record.exc_info)))
            wrapped = line.wrap(self.console, max(1, self.console.width - 4))
            self.console.print(Text("\n    ").join(wrapped), soft_wrap=True)
        except Exception:
            self.handleError(record)
