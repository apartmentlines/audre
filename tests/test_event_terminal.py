"""Exercise the real cmd2 prompt and log controls through an isolated pseudo-terminal."""

from __future__ import annotations

import fcntl
import json
import os
import select
import shutil
import signal
import struct
import subprocess
import sys
import time
import termios
from pathlib import Path
from datetime import UTC, datetime, timedelta

import pytest
from cmd2.history import History

from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.diagnostics.events import EventWriter
from audre.diagnostics.events import AuditLifecycle
from audre.diagnostics.reader import EventReader
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Event
from audre.domain.event_queries import LocalEventQuery
from audre.storage.database import Database
from audre.users.service import UserService
from .test_retrieval_tracking import TrackingFixture

try:
    from lzma import decompress
except ModuleNotFoundError:
    from bz2 import decompress


class TerminalSession:
    """Bound every terminal read and keep captured bytes for useful failure reports."""

    master: int

    def __init__(self, *, prompt_fixture: bool = False) -> None:
        self.master, slave = os.openpty()
        self.process: subprocess.Popen[bytes] = subprocess.Popen(
            (
                [sys.executable, str(Path(__file__).parent / "workers" / "repl_worker.py")]
                if prompt_fixture
                else [sys.executable, "-m", "audre"]
            ),
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=os.environ | {"TERM": "xterm-256color", "PROMPT_TOOLKIT_NO_CPR": "1"},
            start_new_session=True,
        )
        os.close(slave)
        self.captured: bytes = b""

    def send(self, value: str) -> None:
        os.write(self.master, value.encode())

    def until(self, value: str, timeout: float = 10) -> bytes:
        deadline = time.monotonic() + timeout
        received = b""
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.master], [], [], max(0, deadline - time.monotonic()))
            if ready:
                received += os.read(self.master, 65536)
                if value.encode() in received:
                    self.captured += received
                    return received
        self.captured += received
        raise AssertionError(f"Terminal did not show {value!r}: {self.captured!r}")

    def close(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait(timeout=5)
            os.close(self.master)


def test_repl_target_name_completion_executes_canonical_selection() -> None:
    """Complete a quoted multiword name in a real prompt and inspect exactly that target."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    fixture = TrackingFixture(database)
    collection = fixture.collection(empty=True)
    collection.completion.metadata.name = "Target display name"
    collection.completion.metadata.description = "Metadata completion verified"
    fixture.publish(collection)
    database.close()
    terminal = TerminalSession()
    try:
        fcntl.ioctl(terminal.master, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 140, 0, 0))
        terminal.until("audre>")
        terminal.send('data show discussion --target "Target dis\t')
        terminal.until(fixture.scope.target)
        terminal.send("\n\n")
        terminal.until("Description: Metadata completion verified")
        terminal.send("exit\n")
        assert terminal.process.wait(timeout=10) == 0
    finally:
        terminal.close()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "audre",
            "data",
            "show",
            "discussion",
            "--target",
            fixture.scope.target,
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["data"]["target_metadata"][0]["name"] == "Target display name"


@pytest.mark.skipif(shutil.which("less") is None, reason="requires the less terminal pager")
def test_repl_status_pager_scroll_and_quit() -> None:
    """Scroll a larger requested list through the actual pager and restore the prompt."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    lifecycle = AuditLifecycle(EventWriter(database, SecretRedactor()))
    now = datetime.now(UTC)
    identifiers = [
        str(
            lifecycle.start_run(
                "default", "test", 1, "test", "owner", now + timedelta(seconds=index)
            ).id.value
        )
        for index in range(19)
    ]
    database.close()
    terminal = TerminalSession()
    try:
        fcntl.ioctl(terminal.master, termios.TIOCSWINSZ, struct.pack("HHHH", 8, 120, 0, 0))
        terminal.until("audre>")
        terminal.send("status --limit 19\n")
        terminal.until(identifiers[-1])
        terminal.send(" ")
        terminal.until(identifiers[8])
        terminal.send("q")
        terminal.until("audre>")
        terminal.send("quit\n")
        assert terminal.process.wait(timeout=10) == 0
    finally:
        terminal.close()


@pytest.mark.parametrize("bracketed", [False, True])
def test_repl_pasted_password_preserves_characters(bracketed: bool) -> None:
    """Authenticate the exact pasted secret after real terminal enrollment and confirmation."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    password = " pasted-!@#$%^&*()_+-=[]{};:'\",.<>/?`~\\é用户 "
    pasted = f"\x1b[200~{password}\x1b[201~" if bracketed else password
    terminal = TerminalSession()
    try:
        terminal.until("audre>")
        terminal.send("users add reader@example.com\n")
        terminal.until("Password:")
        terminal.send(pasted + "\n")
        terminal.until("Confirm password:")
        terminal.send(pasted + "\n")
        terminal.until("created with no grants")
        service = UserService(database, setup.paths.config_dir)
        assert service.authenticate("reader@example.com", password) is not None
        assert password.encode() not in terminal.captured
        terminal.send("exit\n")
        assert terminal.process.wait(timeout=10) == 0
        history = decompress((setup.paths.state_dir / "shell-history.dat").read_bytes())
        assert [item.raw for item in History.from_json(history.decode())] == ["exit"]
    finally:
        terminal.close()
        database.close()


def test_repl_stream_preserves_partial_input_and_supports_controls() -> None:
    """A live alert prints above a real prompt; the partially entered command still executes."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    writer = EventWriter(database, SecretRedactor())
    terminal = TerminalSession(prompt_fixture=True)
    try:
        terminal.until("audre>")
        terminal.send("logs --tail 0 --follow\n")
        terminal.until("Following logs")
        terminal.send("logs ref")
        writer.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="warning",
                operation="test",
                message="LIVE-PROMPT-MARKER",
            )
        )
        terminal.until("LIVE-PROMPT-MARKER")
        terminal.send("ine --severity debug\n")
        terminal.until("Log filters updated")
        writer.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="debug",
                operation="test.detail",
                message="DEBUG-PROMPT-MARKER",
            )
        )
        terminal.until("DEBUG-PROMPT-MARKER")
        terminal.send("question\n")
        terminal.until("EXCLUSIVE-QUESTION:")
        writer.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="info",
                operation="test",
                message="QUEUED-PROMPT-MARKER",
            )
        )
        terminal.send("private-answer\n")
        output = terminal.until("QUEUED-PROMPT-MARKER")
        assert output.index(b"ANSWER:private-answer") < output.index(b"QUEUED-PROMPT-MARKER")
        terminal.send("logs stop\n")
        terminal.until("Log view stopped")
        terminal.send("exit\n")
        assert terminal.process.wait(timeout=10) == 0
        assert b"\x1b[" in terminal.captured
    finally:
        terminal.close()
        database.close()


def test_direct_follow_interrupt_detaches_without_cancelling_run() -> None:
    """The direct machine follower responds to Ctrl+C and preserves ongoing run state."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    writer = EventWriter(database, SecretRedactor())
    run = AuditLifecycle(writer).start_run(
        "default", "synthetic", os.getpid(), "synthetic", "owner", datetime.now(UTC)
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "audre",
            "logs",
            "--run",
            str(run.id.value),
            "--tail",
            "0",
            "--follow",
            "--json",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        readable, _, _ = select.select([process.stdout], [], [], 10)
        assert readable
        assert b'"type":"checkpoint"' in process.stdout.readline()
        process.send_signal(signal.SIGINT)
        output, errors = process.communicate(timeout=10)
        assert process.returncode == 130, errors
        assert b'"reason":"detached"' in output
        assert (
            EventReader(database).scan(LocalEventQuery(run_id=run.id.value)).run_outcome
            == "running"
        )
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        database.close()
