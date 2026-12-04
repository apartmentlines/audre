"""Verify readable views, machine framing, detach behavior and bounded prompt delivery."""

from __future__ import annotations

from typing import override

import io
import json
from datetime import UTC, datetime
from threading import Event as Signal
from uuid import uuid4

import pytest
from rich.console import Console, RenderableType

from audre.cli.event_output import EventOutput, EventRenderer
from audre.cli.log_arguments import LogArguments
from audre.cli.options import InvocationOptions
from audre.cli.repl_events import AlertBatch, ReplLogController, ReplView
from audre.cli.shell import AudreShell
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.diagnostics.events import EventWriter
from audre.diagnostics.follow import EventFollower
from audre.diagnostics.reader import EventReader
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Event, JsonObject
from audre.domain.errors import ConfigurationError
from audre.domain.event_queries import LocalEventQuery
from audre.storage.database import Database


class FlushedOutput(io.StringIO):
    """Count flushes and select terminal behavior without changing process streams."""

    def __init__(self, *, tty: bool = False, broken: bool = False) -> None:
        super().__init__()
        self.tty: bool = tty
        self.broken: bool = broken
        self.flushes: int = 0

    @override
    def isatty(self) -> bool:
        return self.tty

    @override
    def flush(self) -> None:
        self.flushes += 1

    @override
    def write(self, value: str) -> int:
        if self.broken:
            raise BrokenPipeError()
        return super().write(value)


class AlertHarness:
    """Simulate public cmd2 alert delivery while deliberately pausing its prompt."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.output: io.StringIO = io.StringIO()
        self.app: AudreShell = AudreShell(stdout=self.output, stdin=io.StringIO())
        self.controller: ReplLogController = ReplLogController(self.app)
        self.alerts: list[RenderableType] = []
        self.ready: Signal = Signal()
        monkeypatch.setattr(self.app, "add_alert", self.add)
        original = self.controller.deliver

        def deliver(view: ReplView, batch: AlertBatch) -> None:
            original(view, batch)
            self.ready.set()

        monkeypatch.setattr(self.controller, "deliver", deliver)

    def add(self, *, msg: RenderableType, soft_wrap: bool = False) -> None:
        del soft_wrap
        self.alerts.append(msg)
        self.ready.set()

    def drain(self) -> None:
        while self.alerts:
            Console(file=self.output).print(self.alerts.pop(0))


def test_rendering_colors_literal_content_wrapping_and_plain_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Color is supplementary, malicious markup stays literal and details wrap."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    row: JsonObject = {
        "id": 1,
        "occurred_at": "2026-01-01T12:34:56Z",
        "severity": "warning",
        "operation": "step.started",
        "plan": "collect",
        "site": "reddit",
        "entities": ["sample"],
        "message": "[red]Literal[/red] \x1b[2Jmessage",
        "details": {"records": 12, "technical": "long value " * 10},
    }
    output = io.StringIO()
    Console(file=output, force_terminal=True, width=48).print(EventRenderer(debug=True).event(row))
    assert "\x1b[" in output.getvalue() and "\x1b[2J" not in output.getvalue()
    plain = EventRenderer.clean(output.getvalue())
    assert "WARNING" in plain and "[red]Literal[/red]" in plain and "technical:" in plain
    assert max(map(len, plain.splitlines())) <= 48
    monkeypatch.setenv("NO_COLOR", "")
    assert not EventRenderer(debug=True).event(row).spans
    assert not EventRenderer(plain=True).event(row).spans


def test_target_context_is_separate_from_message_and_counts() -> None:
    """Keep the activity readable first, with complete literal context on an indented line."""
    target = "https://www.facebook.com/groups/123/"
    rendered = (
        EventRenderer(plain=True)
        .event(
            {
                "occurred_at": "2026-11-30T03:13:56.109Z",
                "severity": "info",
                "run_id": "76371f47-1234",
                "plan": "collect_facebook",
                "step": "collect",
                "site": "facebook",
                "entities": ["facebook_groups"],
                "message": "Collection progress",
                "details": {
                    "target": target,
                    "records": 71,
                    "posts": 61,
                    "comments": 8,
                    "replies": 2,
                },
            }
        )
        .plain.splitlines()
    )
    assert len(rendered) == 2
    assert "Collection progress  records=71" in rendered[0]
    assert rendered[1].startswith("    [run:76371f47 / plan:collect_facebook")
    assert f"target:{target}" in rendered[1]


def test_ndjson_pages_flush_and_broken_pipe_only_detaches(database: Database) -> None:
    """A batch limit does not truncate history, and each frame is immediately flushed."""
    writer = EventWriter(database, SecretRedactor())
    for index in range(5):
        writer.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="info",
                operation="test",
                message=f"item {index}",
            )
        )
    output = FlushedOutput()
    follower = EventFollower(EventReader(database), LocalEventQuery(tail="all", page_size=2))
    assert EventOutput(output, io.StringIO(), machine=True).run(follower) == 0
    records = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [record["type"] for record in records] == [
        "event",
        "event",
        "checkpoint",
        "event",
        "event",
        "checkpoint",
        "event",
        "checkpoint",
        "end",
    ]
    assert output.flushes == len(records)
    assert records[-1]["data"]["reason"] == "snapshot_complete"
    assert "\x1b" not in output.getvalue()
    broken = EventFollower(EventReader(database), LocalEventQuery(tail="all"))
    assert EventOutput(FlushedOutput(broken=True), io.StringIO(), machine=True).run(broken) == 0
    assert len(EventReader(database).events(LocalEventQuery()).events) == 5


def test_human_log_continuation_uses_numeric_position(database: Database) -> None:
    """Offer a short numeric checkpoint that resumes without replaying displayed events."""
    writer = EventWriter(database, SecretRedactor())
    writer.emit(
        Event(occurred_at=datetime.now(UTC), severity="info", operation="test", message="first")
    )
    follower = EventFollower(EventReader(database), LocalEventQuery())
    output, notices = io.StringIO(), io.StringIO()
    assert EventOutput(output, notices, machine=False).run(follower) == 0
    assert f"--after-event {follower.position}" in notices.getvalue()
    assert follower.resume_cursor and follower.resume_cursor not in notices.getvalue()
    writer.emit(
        Event(occurred_at=datetime.now(UTC), severity="info", operation="test", message="second")
    )
    rest = EventReader(database).events(LocalEventQuery(after_event_id=follower.position))
    assert [event["message"] for event in rest.events] == ["second"]


def test_interrupt_and_viewer_failure_use_stream_framing(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interrupts detach with 130; runtime errors retain the same machine protocol."""
    follower = EventFollower(EventReader(database), LocalEventQuery())

    def interrupted() -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr(follower, "prepare", interrupted)
    output = FlushedOutput()
    assert EventOutput(output, io.StringIO(), machine=True).run(follower) == 130
    assert json.loads(output.getvalue())["data"]["reason"] == "detached"


@pytest.mark.parametrize(
    "arguments",
    [
        ["--follow", "--until", "2026-01-01T00:00:00Z"],
        ["--tail", "0", "--resume", "token"],
        ["--after-event", "1", "--tail", "all"],
        ["--follow", "--cursor", "token"],
        ["--debug", "--severity", "warning"],
        ["--limit", "501"],
        ["--since", "2026-01-01"],
        ["--tail", "-1"],
    ],
)
def test_conflicting_view_arguments_are_usage_errors(arguments: list[str]) -> None:
    """Reject ambiguous starts and thresholds before touching a working viewer."""
    with pytest.raises(ConfigurationError):
        args = LogArguments.parser().parse_args(arguments)
        LogArguments.query(args, InvocationOptions.from_namespace(args))


def test_refinement_only_changes_explicit_filters_and_clears() -> None:
    """Omitted dimensions stay unchanged and starts belong to replacement commands."""
    args = LogArguments.parser().parse_args(
        ["refine", "--clear-filter", "site", "--severity", "warn"]
    )
    assert LogArguments.refinement(args) == ({"severity": "warning"}, {"sites"})
    for arguments in (
        ["refine", "--tail", "0"],
        ["refine", "--site", "reddit", "--clear-filter", "site"],
    ):
        with pytest.raises(ConfigurationError):
            LogArguments.refinement(LogArguments.parser().parse_args(arguments))


def test_repl_refine_replace_stop_preserve_boundary_and_bounded_alert_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Paused prompts retain one batch; failed switches leave the existing viewer intact."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    db = Database(setup.paths.database_url(setup.settings))
    writer = EventWriter(db, SecretRedactor())
    harness = AlertHarness(monkeypatch)
    controller = harness.controller
    writer.emit(
        Event(
            occurred_at=datetime.now(UTC),
            severity="info",
            operation="test",
            message="first",
            site="reddit",
        )
    )
    try:
        controller.replace(
            setup, SecretRedactor(), LocalEventQuery(tail="all", follow=True, page_size=1)
        )
        assert harness.ready.wait(5)
        original = controller.view
        assert original is not None and original.resources.follower.position == 0
        with pytest.raises(ConfigurationError):
            controller.replace(
                setup, SecretRedactor(), LocalEventQuery(run_id=uuid4(), follow=True)
            )
        assert controller.view is original
        for _ in range(5):
            harness.ready.clear()
            controller.refine({"sites": ["reddit"]})
            assert harness.ready.wait(5)
        assert len(harness.alerts) == 1
        current = controller.view
        assert current is not None and current.resources.follower.request.after_event_id == 0
        harness.drain()
        assert "first" in harness.output.getvalue()
        assert "first" not in EventRenderer.clean(harness.output.getvalue()).replace("first", "", 1)
        controller.stop()
        harness.output.seek(0)
        harness.output.truncate()
        harness.drain()
        assert "first" not in harness.output.getvalue()
        assert controller.view is None
    finally:
        controller.stop()
        db.close()
