"""Exercise shared direct/shell commands, private account input and distinct execution outcomes."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from audre.cli.options import InvocationOptions
from audre.cli.parsers import entity_choices, user_choices
from audre.cli.shell import AudreShell
from audre.config.credentials import Credentials
from audre.config.paths import Setup
from audre.diagnostics.events import EventWriter
from audre.plans.runner import RunService
from audre.storage.locks import Ownership
from audre.users.service import UserService
from test_runner import MemoryWorker, RunnerFixture


class TerminalInput(io.StringIO):
    """Select prompt paths while tests replace actual private user input."""

    def isatty(self) -> bool:
        return True


class CommandFixture:
    """Use real services and storage behind cmd2 with deterministic browser/site boundaries."""

    def __init__(self, runner: RunnerFixture) -> None:
        self.runner = runner
        self.output = io.StringIO()
        self.shell = AudreShell(
            InvocationOptions(machine=True), stdin=io.StringIO(), stdout=self.output
        )

    def command(self, command: str) -> dict[str, Any]:
        self.output.seek(0)
        self.output.truncate()
        self.shell.onecmd_plus_hooks(command)
        return json.loads(self.output.getvalue())

    def events(self, command: str) -> list[dict[str, Any]]:
        """Read the versioned NDJSON contract of a log viewer."""
        self.output.seek(0)
        self.output.truncate()
        self.shell.onecmd_plus_hooks(command)
        return [json.loads(line) for line in self.output.getvalue().splitlines()]


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> Iterator[CommandFixture]:
    fixture = RunnerFixture()

    def service(setup: Setup, credentials: Credentials, writer: EventWriter) -> RunService:
        return RunService(
            setup,
            credentials,
            writer,
            fixture.registry,
            fixture.library,
            worker_factory=MemoryWorker,
        )

    monkeypatch.setattr("audre.cli.shell.RunService", service)
    try:
        yield CommandFixture(fixture)
    finally:
        fixture.database.close()


def test_run_validate_status_logs_export_share_real_library_outcomes(
    commands: CommandFixture,
) -> None:
    assert commands.command("validate default")["status"] == "success"
    assert all(site.calls == 0 for site in commands.runner.sites.values())
    result = commands.command(
        "run default --pacing fast --execution-mode parallel --non-interactive"
    )
    assert result["status"] == "succeeded" and commands.shell.command_status == 0
    assert commands.runner.service.validate("default").profile.execution_mode == "sequential"
    status = commands.command("status")
    run = status["data"]["runs"][0]
    assert run["attempt_count"] == 2
    run_id = run["id"]
    logs = commands.events(f"logs --run {run_id} --limit 2")
    assert sum(record["type"] == "event" for record in logs) > 2
    assert logs[-1]["type"] == "end" and logs[-1]["data"]["resume_cursor"]
    export = commands.command(f"diagnostics export {run_id}")
    assert Path(export["data"]["path"]).is_file()
    assert commands.command("logs --since 2026-01-01")["status"] == "configuration"
    assert commands.shell.command_status == 2


def test_execution_exit_codes_distinguish_defer_failure_overlap_and_cancel(
    commands: CommandFixture,
) -> None:
    commands.runner.sites["facebook"].mode = "auth"
    assert commands.command("run default --non-interactive")["status"] == "deferred"
    assert commands.shell.command_status == 3
    commands.runner.sites["facebook"].mode = "hard"
    assert commands.command("run default --non-interactive")["status"] == "failed"
    assert commands.shell.command_status == 1
    path = commands.runner.setup.paths.config_dir / "profiles" / "default.toml"
    with Ownership(commands.runner.database).profile(path):
        assert commands.command("run default")["status"] == "ownership_unavailable"
        assert commands.shell.command_status == 4
    commands.runner.sites["facebook"].mode = "cancel"
    assert commands.command("run default --non-interactive")["status"] == "cancelled"
    assert commands.shell.command_status == 130


def test_progress_display_failure_does_not_cancel_foreground_execution(
    commands: CommandFixture, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A broken renderer preserves recording and the single final stdout envelope."""

    def failed(*args: object) -> None:
        raise RuntimeError("synthetic display failure")

    monkeypatch.setattr("audre.cli.event_output.EventOutput.scan", failed)
    result = commands.command("run default --non-interactive")
    assert result["status"] == "succeeded" and commands.shell.command_status == 0
    assert "synthetic display failure" in capsys.readouterr().err


def test_password_stdin_grants_revocation_deletion_and_history(commands: CommandFixture) -> None:
    password = " exact-password!^*123 "
    commands.shell.stdin = io.StringIO(password + "\n")
    assert (
        commands.command("users add Alice --password-stdin --non-interactive")["status"]
        == "success"
    )
    users = UserService(commands.runner.database, commands.runner.setup.paths.config_dir)
    assert users.authenticate("alice", password) is not None
    assert users.list()[0].entities == []
    assert commands.command("users grant alice reddit_subreddits")["status"] == "success"
    listed = commands.command("users list")
    assert listed["data"]["users"][0]["entities"] == ["reddit_subreddits"]
    assert commands.command("users revoke alice reddit_subreddits")["status"] == "success"
    commands.shell.stdin = io.StringIO("replacement-password!^*\n")
    assert commands.command("users passwd alice --password-stdin")["status"] == "success"
    assert users.authenticate("alice", password) is None
    assert commands.command("users delete alice --non-interactive")["status"] == "configuration"
    assert users.list()
    assert commands.command("users delete alice --yes --non-interactive")["status"] == "success"
    assert users.list() == []
    assert (
        commands.command("users add bob --password should-never-be-printed")["status"]
        == "configuration"
    )
    assert "should-never-be-printed" not in commands.output.getvalue()
    assert password not in commands.output.getvalue() and "users add" not in str(
        commands.shell.history
    )


def test_hidden_password_confirmation_and_declined_deletion(
    commands: CommandFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands.shell.stdin = TerminalInput()
    supplied = iter(
        ["private-password", "different-password", "private-password", "private-password"]
    )
    monkeypatch.setattr("audre.cli.shell.getpass.getpass", lambda prompt: next(supplied))
    assert commands.command("users add alice")["status"] == "configuration"
    users = UserService(commands.runner.database, commands.runner.setup.paths.config_dir)
    assert users.list() == []
    assert commands.command("users add alice")["status"] == "success"
    prompts: list[str] = []

    def decline(prompt: str, **kwargs: object) -> str:
        prompts.append(prompt)
        return "no"

    monkeypatch.setattr(commands.shell, "read_input", decline)
    assert commands.command("users delete alice")["status"] == "cancelled"
    assert users.list() and "alice" in prompts[0]
    assert "private-password" not in str(commands.shell.history)


def test_completion_respects_per_command_setup_and_current_accounts(
    commands: CommandFixture, tmp_path: Path
) -> None:
    commands.shell.stdin = io.StringIO("fixture-password\n")
    commands.command("users add alice --password-stdin")
    assert user_choices(commands.shell, {}).to_strings() == ("alice",)
    assert set(entity_choices(commands.shell, {}).to_strings()) == {
        "facebook_groups",
        "reddit_subreddits",
    }
    assert (
        user_choices(commands.shell, {"config_dir": [str(tmp_path / "missing")]}).to_strings() == ()
    )
    assert user_choices(commands.shell, {}).to_strings() == ("alice",)


def test_real_direct_account_and_diagnostic_commands_with_custom_config(tmp_path: Path) -> None:
    config = tmp_path / "custom config"
    command = [sys.executable, "-m", "audre"]

    def run(arguments: list[str], password: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*command, *arguments, "--config-dir", str(config), "--json", "--non-interactive"],
            input=password,
            capture_output=True,
            text=True,
            check=False,
        )

    assert run(["init"]).returncode == 0
    added = run(["users", "add", "alice", "--password-stdin"], "direct-password!^*\n")
    assert added.returncode == 0, added.stderr
    assert run(["users", "grant", "alice", "facebook_groups"]).returncode == 0
    listed = run(["users", "list"])
    assert json.loads(listed.stdout)["data"]["users"][0]["entities"] == ["facebook_groups"]
    assert run(["status"]).returncode == run(["logs", "--severity", "warning"]).returncode == 0
    invalid = run(["validate", "default"])
    assert (
        invalid.returncode == 2
        and "collect_facebook.toml" in invalid.stdout
        and "targets" in invalid.stdout
    )
    assert run(["users", "delete", "alice", "--yes"]).returncode == 0
    for name in ("run", "validate", "status", "logs", "users", "diagnostics"):
        help_result = subprocess.run(
            [*command, name, "--help"], capture_output=True, text=True, check=False
        )
        assert help_result.returncode == 0 and help_result.stdout
