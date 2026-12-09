"""Check terminal presentation, redirected output, and retained diagnostic detail."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import logging
from pathlib import Path
from typing import override

import pytest

from audre.supervisor.output import Feed, FeedHandler


class TerminalStream(StringIO):
    """Provide terminal detection without forcing Rich to bypass environment settings."""

    @override
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize("mode", ["terminal", "redirected", "no_color", "dumb"])
def test_feed_color_and_literal_wrapping(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Color is optional; external content stays literal and continuations retain indentation."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb" if mode == "dumb" else "xterm-256color")
    if mode == "no_color":
        monkeypatch.setenv("NO_COLOR", "1")
    stream = StringIO() if mode == "redirected" else TerminalStream()
    handler = FeedHandler(stream=stream)
    handler.set_profiles(["alpha"])
    handler.console.width = 60
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "", (), None)
    record.feed = (
        "alpha",
        "discussions",
        "REPAIR",
        "Inspecting parser evidence and verifying the failing operation",
        "[bold red]literal[/bold red]\n\x1b[2Jclear\rspoof\x1b]0;title\x07",
    )
    handler.handle(record)
    output = stream.getvalue()
    assert ("\x1b[" in output) == (mode == "terminal")
    plain = FeedHandler.clean(output)
    assert "alpha / discussions" in plain
    assert "REPAIR" in plain
    assert "[bold red]literal[/bold red]" in plain
    assert "clear\\x0dspoof" in plain
    assert "title" not in plain
    assert all(line.startswith("    ") for line in plain.splitlines()[1:])
    assert all(len(line) <= 60 for line in plain.splitlines())


@pytest.mark.parametrize("debug", [False, True])
def test_tracebacks_stay_in_plain_log_unless_debug(
    debug: bool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The terminal explains errors concisely while the log retains their full traceback."""
    stream = StringIO()
    terminal = FeedHandler(debug=debug, stream=stream)
    terminal.console.width = 120
    path = tmp_path / "supervisor.log"
    disk = logging.FileHandler(path)
    logger = logging.getLogger()
    logger.addHandler(terminal)
    logger.addHandler(disk)
    try:
        with caplog.at_level(logging.INFO):
            try:
                raise RuntimeError("Cannot read repair response")
            except RuntimeError:
                Feed.event(
                    "STOPPED",
                    "Cannot read repair response",
                    profile="alpha",
                    plan="one",
                    level=logging.ERROR,
                    exc_info=True,
                )
    finally:
        logger.removeHandler(terminal)
        logger.removeHandler(disk)
        disk.close()
    assert ("Traceback" in stream.getvalue()) is debug
    assert "alpha / one" in stream.getvalue()
    assert "Cannot read repair response" in stream.getvalue()
    saved = path.read_text()
    assert "Traceback" in saved
    assert "alpha / one: STOPPED" in saved
    assert "\x1b" not in saved


def test_concurrent_events_remain_whole(caplog: pytest.LogCaptureFixture) -> None:
    """One profile's multiline repair detail cannot be mixed with another profile's event."""
    stream = StringIO()
    handler = FeedHandler(stream=stream)
    handler.console.width = 120
    logger = logging.getLogger()
    logger.addHandler(handler)

    def report(number: int) -> None:
        """Publish a uniquely identifiable multiline event."""
        Feed.event(
            "REPAIR", f"message-{number}", profile=f"profile-{number}", details=f"end-{number}"
        )

    try:
        with caplog.at_level(logging.INFO), ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(report, range(20)))
    finally:
        logger.removeHandler(handler)
    lines = stream.getvalue().splitlines()
    assert len(lines) == 40
    for header, detail in zip(lines[::2], lines[1::2], strict=True):
        number = header.rsplit("message-", 1)[1]
        assert detail == f"    end-{number}"
