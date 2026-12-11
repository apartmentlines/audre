"""Check supervisor assumptions against real CLI envelopes, execution, and publication."""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
import os
from pathlib import Path
import shlex
from threading import Event
from typing import override

import pytest

from audre.config.credentials import Credentials
from audre.config.paths import Setup
from audre.diagnostics.events import EventWriter
from audre.plans.runner import RunService
from audre.supervisor.__main__ import Application
from audre.supervisor.models import Settings, State
from audre.supervisor.processes import LaunchGate, Processes
from audre.supervisor.runner import Supervisor
from tests.test_commands import CommandFixture
from tests.test_runner import MemoryWorker, RunnerFixture


@pytest.fixture
def codex_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Supply a local CLI stand-in without requiring an installed Codex or login."""
    directory = tmp_path / "bin"
    directory.mkdir()
    executable = directory / "codex"
    executable.write_text('#!/bin/sh\n[ "$1" = "--version" ]\n')
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ.get('PATH', os.defpath)}")
    return executable


@pytest.mark.usefixtures("codex_executable")
def test_codex_startup_check() -> None:
    """Check executable startup without requesting an agent session."""
    Application.check_codex()


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("failure", ["missing", "not-executable", "interpreter", "exit"])
def test_codex_startup_failure_prevents_collection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    codex_executable: Path,
    resume: bool,
    failure: str,
) -> None:
    """A restricted scheduler PATH or broken CLI fails before preparing any profiles."""
    monkeypatch.setenv("PATH", str(codex_executable.parent))
    if failure == "missing":
        codex_executable.unlink()
    elif failure == "not-executable":
        codex_executable.chmod(0o600)
    elif failure == "interpreter":
        codex_executable.write_text("#!/usr/bin/env missing-codex-runtime\n")
    else:
        codex_executable.write_text("#!/bin/sh\nexit 1\n")
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    directory = tmp_path / "execution"

    def check_repository(path: Path) -> None:
        """Accept the isolated repository without requiring Git on the restricted PATH."""
        assert path == repository

    def prepare(runner: Supervisor, *, resume: bool) -> None:
        """Reject any attempt to start profile work with unusable repair tooling."""
        del runner, resume
        pytest.fail("Profile preparation must not start")

    monkeypatch.setattr(Application, "check_repository", staticmethod(check_repository))
    monkeypatch.setattr(Supervisor, "prepare", prepare)
    if resume:
        directory.mkdir()
        settings = Settings(
            profiles=["first"], codex_profile="repair", repository=repository, directories={}
        )
        (directory / "state.json").write_text(State(settings=settings).model_dump_json())
        arguments = ["--resume", str(directory)]
    else:
        arguments = ["first", "--repository", str(repository), "--directory", str(directory)]
    assert Application().run(arguments) == 2
    assert "Cannot start Codex CLI" in capsys.readouterr().err
    assert "PATH" in (directory / "supervisor.log").read_text()


def test_installed_editable_checkout_preflight() -> None:
    """The checked-out entry point accepts the required existing editable environment."""
    Application.check_repository(Path(__file__).resolve().parents[1])


@pytest.mark.parametrize(
    ("options", "expected"),
    [([], "audre-repair"), (["--codex-profile", "custom-repair"], "custom-repair")],
)
def test_new_execution_codex_profile(options: list[str], expected: str) -> None:
    """New executions use the repair default unless the caller selects another profile."""
    app = Application()
    settings = app.settings(app.parser().parse_args(["first", *options]))
    assert settings.codex_profile == expected


@pytest.mark.parametrize("options", [[], ["--codex-profile", "audre-repair"]])
@pytest.mark.usefixtures("codex_executable")
def test_resume_preserves_saved_codex_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    """Resume keeps its saved profile and rejects even an explicit default override."""
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    directory = tmp_path / "execution"
    directory.mkdir()
    settings = Settings(
        profiles=["first"],
        codex_profile="saved-repair",
        repository=repository,
        directories={},
    )
    (directory / "state.json").write_text(State(settings=settings).model_dump_json())
    prepared: list[str] = []

    def prepare(runner: Supervisor, *, resume: bool) -> None:
        """Observe resumed settings without starting collectors."""
        assert resume
        prepared.append(runner.settings.codex_profile)

    def check_repository(path: Path) -> None:
        """Accept the isolated checkout used to exercise resume."""
        assert path == repository

    def run(runner: Supervisor) -> int:
        """Finish without launching collection or repair."""
        assert runner.settings.codex_profile == "saved-repair"
        return 0

    monkeypatch.setattr(Application, "check_repository", staticmethod(check_repository))
    monkeypatch.setattr(Supervisor, "prepare", prepare)
    monkeypatch.setattr(Supervisor, "run", run)
    result = Application().run(["--resume", str(directory), *options])
    assert result == (2 if options else 0)
    assert prepared == ([] if options else ["saved-repair"])


@pytest.mark.usefixtures("codex_executable")
def test_setup_failure_keeps_traceback_in_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Even a preflight failure retains diagnostics and restores the caller's logging setup."""
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    directory = tmp_path / "execution"

    def check_repository(path: Path) -> None:
        """Accept only this test checkout."""
        assert path == repository

    def prepare(runner: Supervisor, *, resume: bool) -> None:
        """Fail before collection, as a configuration query might."""
        del runner, resume
        raise RuntimeError("Configuration query failed")

    monkeypatch.setattr(Application, "check_repository", staticmethod(check_repository))
    monkeypatch.setattr(Supervisor, "prepare", prepare)
    logger = logging.getLogger()
    handlers, level = logger.handlers[:], logger.level
    result = Application().run(
        ["first", "--repository", str(repository), "--directory", str(directory)]
    )
    assert result == 2
    assert logger.handlers == handlers
    assert logger.level == level
    output = capsys.readouterr()
    assert output.out == ""
    assert "STOPPED" in output.err
    assert "Configuration query failed" in output.err
    assert "Traceback" not in output.err
    saved = (directory / "supervisor.log").read_text()
    assert "Traceback" in saved
    assert "Configuration query failed" in saved


class CommandTransport(Processes):
    """Replace only process creation, retaining the actual command handlers and database."""

    def __init__(self, commands: CommandFixture) -> None:
        super().__init__(Event(), 30)
        self.commands: CommandFixture = commands

    @override
    def run(
        self,
        command: list[str],
        directory: Path,
        name: str,
        *,
        cwd: Path,
        timeout: float | None = 90,
        gate: LaunchGate | None = None,
        started: Callable[[int], None] | None = None,
        progress: Callable[[], None] | None = None,
        waiting: Callable[[], None] | None = None,
        stdin: Path | None = None,
    ) -> int:
        """Capture authentic machine output for the supervisor to interpret."""
        del cwd, timeout, gate, started, progress, waiting, stdin
        assert command[1:3] == ["-m", "audre"]
        directory.mkdir(parents=True, exist_ok=True)
        result = self.commands.command(shlex.join(command[3:]))
        (directory / f"{name}.stdout").write_text(json.dumps(result))
        return self.commands.shell.command_status


def test_supervisor_accepts_real_collection_and_publication_contracts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real single-target collection advances both configured plans and verifies their records."""
    fixture = RunnerFixture()

    def service(setup: Setup, credentials: Credentials, writer: EventWriter) -> RunService:
        """Keep website access deterministic while exercising the actual execution service."""
        return RunService(
            setup,
            credentials,
            writer,
            fixture.registry,
            fixture.library,
            worker_factory=MemoryWorker,
        )

    monkeypatch.setattr("audre.cli.shell.RunService", service)
    directory = tmp_path / "supervision"
    directory.mkdir()
    settings = Settings(
        profiles=["default"],
        codex_profile="unused",
        repository=tmp_path,
        directories={"config_dir": fixture.setup.paths.config_dir},
    )
    runner = Supervisor(directory, State(settings=settings))
    runner.processes = CommandTransport(CommandFixture(fixture))
    try:
        runner.prepare(resume=False)
        runner.run_profile(0, runner.state.profiles[0])
        targets = [target for plan in runner.state.profiles[0].plans for target in plan.targets]
        assert len(targets) == 2
        assert all(target.status == "succeeded" for target in targets)
        for target in targets:
            verified = json.loads((target.attempts[0].directory / "verified.json").read_text())
            assert verified["total_records"] == 1
            assert verified["records_sampled"] == 1
        assert all(site.calls == 1 for site in fixture.sites.values())
    finally:
        fixture.database.close()
