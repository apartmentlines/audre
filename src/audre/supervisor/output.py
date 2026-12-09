"""Render a scrolling event feed while retaining ordinary, contextual log records."""

from __future__ import annotations

from datetime import datetime
import logging
import os
import re
import sys
from typing import ClassVar, TextIO, override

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
            extra={"feed": (context, state, message, details)},
        )


class FeedHandler(logging.Handler):
    """Print literal, wrapping Rich text; serialize whole events through the logging lock."""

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
            context, state, message, details = getattr(
                record, "feed", ("supervisor", record.levelname, record.getMessage(), "")
            )
            line = Text(datetime.fromtimestamp(record.created).astimezone().strftime("%H:%M:%S"))
            line.stylize("dim")
            line.append("  ")
            line.append(self.clean(context).replace("\n", " "), style="bold")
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
