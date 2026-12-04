"""Render readable, styled event views through cmd2's supported Rich console."""

from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import os
import re
from threading import RLock
from typing import TextIO

from cmd2.rich_utils import Cmd2GeneralConsole
from rich.console import Group
from rich.text import Text

from audre.diagnostics.follow import EventFollower
from audre.diagnostics.reader import EventScan
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, ErrorCategory
from audre.domain.event_queries import EventNotice, ViewerRecord


class EventRenderer:
    """Separate human presentation from event storage, selection and transport."""

    ansi: re.Pattern[str] = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
    colors: dict[str, str] = {
        "debug": "dim cyan",
        "info": "bold blue",
        "warning": "bold yellow",
        "error": "bold red",
    }
    count_fields: frozenset[str] = frozenset(
        {
            "inserted",
            "updated",
            "unchanged",
            "skipped",
            "posts",
            "comments",
            "replies",
            "items",
            "records",
            "duration_seconds",
            "elapsed_seconds",
            "delay_seconds",
            "iteration",
        }
    )

    def __init__(self, *, debug: bool = False, plain: bool = False) -> None:
        self.debug: bool = debug
        self.plain: bool = plain

    @classmethod
    def clean(cls, value: object) -> str:
        """Keep literal event content from controlling the terminal or invoking markup."""
        value = cls.ansi.sub("", str(value))
        return "".join(
            character if character >= " " or character in "\n\t" else f"\\x{ord(character):02x}"
            for character in value
        )

    def style(self, value: str) -> str:
        """Honor plain output and NO_COLOR without discarding semantic labels."""
        return (
            ""
            if self.plain or "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb"
            else value
        )

    def event(self, event: JsonObject) -> Text:
        """Build aligned, wrapping text with subdued context and safe metadata detail."""
        severity = str(event.get("severity", "info"))
        timestamp = self.clean(event.get("occurred_at", ""))
        try:
            timestamp = (
                datetime.fromisoformat(timestamp).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + "Z"
            )
        except ValueError:
            pass
        line = Text(overflow="fold")
        line.append(f"{timestamp}  ", style=self.style("dim"))
        line.append(f"{severity.upper():7} ", style=self.style(self.colors.get(severity, "")))
        context = []
        if event.get("run_id"):
            context.append(f"run:{str(event['run_id'])[:8]}")
        for name in ("plan", "step", "site"):
            if event.get(name):
                context.append(f"{name}:{self.clean(event[name])}")
        entities = event.get("entities")
        if isinstance(entities, list) and entities:
            context.append("entity:" + ",".join(self.clean(item) for item in entities))
        message_style = "bold green" if event.get("outcome") == "succeeded" else "bold"
        line.append(self.clean(event.get("message", "")), style=self.style(message_style))
        details = event.get("details")
        if isinstance(details, dict) and details.get("target"):
            context.append(f"target:{self.clean(details['target'])}")
        if isinstance(details, dict) and not self.debug:
            useful = [
                f"{name}={self.clean(value)}"
                for name, value in details.items()
                if name in self.count_fields
            ]
            if useful:
                line.append("  " + "  ".join(useful), style=self.style("dim"))
        if context:
            line.append("\n    [" + " / ".join(context) + "]", style=self.style("dim"))
        if isinstance(details, dict):
            if self.debug:
                line.append(
                    f"\n    #{event.get('id', '?')} {self.clean(event.get('operation', ''))}",
                    style=self.style("dim cyan"),
                )
                for name, value in sorted(details.items()):
                    rendered = (
                        json.dumps(value, ensure_ascii=False, indent=2)
                        if isinstance(value, (dict, list))
                        else self.clean(value)
                    )
                    line.append(f"\n    {self.clean(name)}: ", style=self.style("dim"))
                    line.append(self.clean(rendered).replace("\n", "\n      "))
        return line

    def notice(self, message: str) -> Text:
        """Present viewer notices distinctly without implying an execution failure."""
        return Text(f"NOTICE  {self.clean(message)}", style=self.style("yellow"), overflow="fold")


class EventOutput:
    """Write event views with explicit stdout/stderr and JSON framing contracts."""

    def __init__(
        self,
        output: TextIO,
        notices: TextIO,
        *,
        machine: bool = False,
        debug: bool = False,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.output: TextIO = output
        self.notices: TextIO = notices
        self.machine: bool = machine
        self.renderer: EventRenderer = EventRenderer(debug=debug, plain=not output.isatty())
        self.notice_renderer: EventRenderer = EventRenderer(plain=not notices.isatty())
        self.redactor: SecretRedactor = redactor or SecretRedactor()
        self.seen_notices: deque[str] = deque(maxlen=128)
        self.event_count: int = 0
        self.lock: RLock = RLock()

    def fresh_notices(self, scan: EventScan) -> list[EventNotice]:
        """Coalesce repeated evidence notices with a bounded local cache."""
        result = []
        for notice in scan.batch.notices:
            key = self.notice_key(notice)
            if key not in self.seen_notices:
                self.seen_notices.append(key)
                result.append(notice)
        return result

    def notice_key(self, notice: EventNotice) -> str:
        """Explain each human evidence limitation once while preserving machine detail."""
        return notice.model_dump_json() if self.machine else notice.code

    def render(self, scan: EventScan) -> Group:
        """Build one bounded REPL alert batch without owning the terminal input loop."""
        self.event_count += len(scan.batch.events)
        return Group(
            *(self.renderer.event(event) for event in scan.batch.events),
            *(self.renderer.notice(notice.message) for notice in self.fresh_notices(scan)),
        )

    def has_content(self, scan: EventScan) -> bool:
        """Avoid blank prompt alerts while still acknowledging filtered scan progress."""
        return bool(scan.batch.events) or any(
            self.notice_key(notice) not in self.seen_notices for notice in scan.batch.notices
        )

    def record(self, kind: str, data: JsonObject) -> None:
        """Flush one validated NDJSON record without invoking Rich or cmd2 markup."""
        value = ViewerRecord.model_validate({"type": kind, "data": data})
        self.output.write(value.model_dump_json() + "\n")
        self.output.flush()

    def scan(self, scan: EventScan) -> None:
        """Present a completed page and its checkpoint through the selected output mode."""
        with self.lock:
            self.write_scan(scan)

    def write_scan(self, scan: EventScan) -> None:
        """Serialize whole pages with foreground assistance announcements."""
        self.event_count += len(scan.batch.events)
        for event in scan.batch.events:
            if self.machine:
                self.record("event", event)
            else:
                Cmd2GeneralConsole(file=self.output).print(
                    self.renderer.event(event), soft_wrap=False
                )
        for notice in self.fresh_notices(scan):
            if self.machine:
                self.record("notice", notice.model_dump(mode="json"))
            else:
                Cmd2GeneralConsole(file=self.notices).print(
                    self.notice_renderer.notice(notice.message), soft_wrap=False
                )
        if self.machine:
            self.record("checkpoint", {"cursor": scan.checkpoint})

    def finish(self, follower: EventFollower) -> None:
        """Report an orderly end and the last acknowledged resume position."""
        if self.machine:
            self.record("end", {"reason": follower.reason, "resume_cursor": follower.resume_cursor})
        else:
            if not self.event_count and not follower.request.follow:
                Cmd2GeneralConsole(file=self.output).print("No matching events.")
            if follower.resume_cursor:
                Cmd2GeneralConsole(file=self.notices).print(
                    Text(self.resume_hint(follower.position))
                )

    @staticmethod
    def resume_hint(position: int) -> str:
        """Offer a compact local continuation while machine output retains protected cursors."""
        return f"Continue with --after-event {position} using the same filters and installation."

    def run(self, follower: EventFollower) -> int:
        """View synchronously without turning a viewer failure into collection cancellation."""
        status = 0
        try:
            for scan in follower.pages():
                self.scan(scan)
                follower.acknowledge(scan)
        except KeyboardInterrupt:
            follower.stop()
            follower.reason = "detached"
            status = 130
        except BrokenPipeError:
            follower.stop()
            return 0
        except Exception as exc:
            follower.stop()
            if follower.reason != "transport_error":
                follower.reason = "viewer_error"
            status = (
                2
                if isinstance(exc, AudreError) and exc.category == ErrorCategory.CONFIGURATION
                else 1
            )
            message = self.redactor.text(str(exc))
            try:
                if self.machine:
                    self.record("error", {"message": message})
                else:
                    Cmd2GeneralConsole(file=self.notices).print(
                        self.notice_renderer.notice(message), soft_wrap=False
                    )
            except BrokenPipeError:
                return 0
        finally:
            follower.stop()
        try:
            self.finish(follower)
        except BrokenPipeError:
            pass
        return status
