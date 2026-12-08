"""Check supervisor assumptions against real CLI envelopes, execution, and publication."""

from __future__ import annotations

from collections.abc import Callable
import json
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


def test_installed_editable_checkout_preflight() -> None:
    """The checked-out entry point accepts the required existing editable environment."""
    Application.check_repository(Path(__file__).resolve().parents[1])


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
        stdin: Path | None = None,
    ) -> int:
        """Capture authentic machine output for the supervisor to interpret."""
        del cwd, timeout, gate, started, progress, stdin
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
