"""Exercise shared direct/shell commands, private account input and distinct execution outcomes."""

from __future__ import annotations

from typing import override

import io
import json
import subprocess
import sys
import shlex
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from threading import Event as Cancellation
from pathlib import Path
from typing import Any

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from audre.cli.options import InvocationOptions
from audre.cli.editor import ConfigurationEditor
from audre.cli.parsers import entity_choices, user_choices
from audre.cli.shell import AudreShell
from audre.config.credentials import Credentials
from audre.config.paths import DirectoryOverrides, Setup
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.plans.runner import RunService
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.data import DataService
from audre.storage.tables import RunRow
from audre.users.service import UserService
from .test_runner import MemoryWorker, RunnerFixture
from .test_retrieval_tracking import TrackingFixture
from .test_diagnostic_cleanup import CleanupFixture
from audre.diagnostics.compaction import CompactionResult, SQLiteCompaction


class TerminalInput(io.StringIO):
    """Select prompt paths while tests replace actual private user input."""

    @override
    def isatty(self) -> bool:
        return True


def test_diagnostic_cleanup_cli_and_repl_preview_confirmation_and_vacuum(
    commands: CommandFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Share direct/REPL behavior, preserving previews and refusing unconfirmed deletion."""
    fixture = CleanupFixture(commands.runner.database, commands.runner.setup.paths.state_dir)
    old = fixture.run(40)
    fixture.run(0)
    direct = subprocess.run(
        [sys.executable, "-m", "audre", "diagnostics", "cleanup", "--dry-run", "--json"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert direct.returncode == 0, direct.stderr
    preview = json.loads(direct.stdout)["data"]["cleanup"]
    assert preview["counts"]["events"] == 1
    assert preview["compaction"]["after_bytes"] is None
    assert commands.command("diagnostics cleanup")["status"] == "configuration"
    assert (
        commands.command("diagnostics cleanup --keep-events 0h --yes")["status"] == "configuration"
    )
    protected = commands.command(f"diagnostics cleanup --keep-run {old} --dry-run")
    assert protected["data"]["cleanup"]["counts"]["events"] == 0
    commands.shell.stdin = TerminalInput()

    def decline(*args: object, **kwargs: object) -> str:
        del args, kwargs
        return "n"

    monkeypatch.setattr(commands.shell, "read_input", decline)
    assert commands.command("diagnostics cleanup")["status"] == "cancelled"
    assert commands.shell.command_status == 130
    with Ownership(commands.runner.database).collection():
        assert commands.command("diagnostics cleanup --yes")["status"] == "ownership_unavailable"
        assert commands.shell.command_status == 4
    result = commands.command("diagnostics cleanup --yes")["data"]["cleanup"]
    assert result["counts"]["events"] == 1
    assert result["compaction"]["after_bytes"] is not None
    assert result["compaction"]["error"] is None
    assert (
        commands.command("diagnostics cleanup --dry-run")["data"]["cleanup"]["counts"]["events"]
        == 0
    )


def test_cleanup_reports_committed_deletion_when_compaction_fails(
    commands: CommandFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed rebuild returns nonzero plus deletion counts, without implying rollback."""
    fixture = CleanupFixture(commands.runner.database, commands.runner.setup.paths.state_dir)
    fixture.run(40)
    fixture.run(0)

    def fail(compactor: SQLiteCompaction, result: CompactionResult) -> None:
        del compactor
        result.error = "Controlled compaction failure after committed deletion"

    monkeypatch.setattr(SQLiteCompaction, "compact", fail)
    result = commands.command("diagnostics cleanup --yes")
    assert result["status"] == "error" and commands.shell.command_status == 1
    assert result["data"]["cleanup"]["counts"]["events"] == 1
    assert "compaction failed" in result["data"]["message"]
    assert fixture.preview().counts.events == 0


def test_status_and_run_completion_never_delete_diagnostics(
    commands: CommandFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Observation and collection leave expired diagnostics for explicit cleanup."""
    fixture = CleanupFixture(commands.runner.database, commands.runner.setup.paths.state_dir)
    old = fixture.run(40)
    fixture.run(0)

    def reject(compactor: SQLiteCompaction, result: CompactionResult) -> None:
        del compactor, result
        pytest.fail("An ordinary command tried to rebuild SQLite")

    monkeypatch.setattr(SQLiteCompaction, "compact", reject)
    assert commands.command("status")["status"] == "success"
    assert commands.command("run default")["status"] == "succeeded"
    with commands.runner.database.read() as session:
        assert session.get(RunRow, str(old)) is not None
    assert fixture.preview().counts.events == 1


def test_data_commands_show_target_metadata_and_complete_names(commands: CommandFixture) -> None:
    """Existing inspection commands expose metadata; names complete to entity-scoped URLs."""
    fixture = TrackingFixture(commands.runner.database)
    collection = fixture.collection(empty=True)
    collection.completion.metadata.name = "Target display name"
    collection.completion.metadata.member_count = 0
    fixture.publish(collection)
    listing = commands.command("data show discussion")["data"]
    assert listing["target_metadata"][0]["name"] == "Target display name"
    assert listing["target_metadata"][0]["member_count"] == 0
    result = commands.command(f"data show discussion --target {fixture.scope.target.rstrip('/')}")
    assert result["data"]["target_metadata"][0]["target"] == fixture.scope.target
    assert "observations" not in result["data"]["target_metadata"][0]
    assert commands.command("targets list discussion")["status"] == "configuration"
    assert commands.complete("data show discussion --target ") == (fixture.scope.target,)
    assert commands.complete("data show discussion --target display") == (fixture.scope.target,)
    start = "data show discussion --target "
    items = commands.shell.complete("DISPLAY", start + "DISPLAY", len(start), len(start) + 7)
    assert items.items[0].value == fixture.scope.target
    assert items.items[0].display_meta == "Target display name"
    for fragment in ("display", '"Target dis'):
        document = Document(start + fragment, cursor_position=len(start + fragment))
        completer = commands.shell.main_session.completer
        assert completer is not None
        completed = list(completer.get_completions(document, CompleteEvent()))
        assert len(completed) == 1
        completion = completed[0]
        edited = (
            document.text[: document.cursor_position + completion.start_position] + completion.text
        )
        assert shlex.split(edited) == [
            "data",
            "show",
            "discussion",
            "--target",
            fixture.scope.target,
        ]
    assert commands.complete("data show discussion --target https://www.reddit.com/r/fix") == (
        fixture.scope.target,
    )
    assert commands.command("data show discussion --target missing")["status"] == "configuration"
    duplicate = TrackingFixture(commands.runner.database, community="duplicate")
    other = duplicate.collection(empty=True)
    other.completion.metadata.name = "Target display name"
    duplicate.publish(other)
    foreign = TrackingFixture(commands.runner.database, entity="other", community="hidden")
    hidden = foreign.collection(empty=True)
    hidden.completion.metadata.name = "Target display name"
    foreign.publish(hidden)
    assert set(commands.complete("data show discussion --target display")) == {
        fixture.scope.target,
        duplicate.scope.target,
    }
    document = Document(start + '"Target dis', cursor_position=len(start + '"Target dis'))
    completer = commands.shell.main_session.completer
    assert completer is not None
    matches = list(completer.get_completions(document, CompleteEvent()))
    assert len(matches) == 2
    assert {
        shlex.split(document.text[: document.cursor_position + match.start_position] + match.text)[
            -1
        ]
        for match in matches
    } == {fixture.scope.target, duplicate.scope.target}
    assert commands.complete("data show other --target display") == (foreign.scope.target,)
    assert commands.complete("data clear discussion --target display") == tuple(
        sorted((fixture.scope.target, duplicate.scope.target))
    )
    assert commands.complete("data show missing --target display") == ()
    commands.shell.defaults = InvocationOptions()
    for command, expected in (
        ("data show discussion", "Target display name"),
        (f"data show discussion --target {fixture.scope.target}", "Subscribers: 0"),
    ):
        commands.output.seek(0)
        commands.output.truncate()
        commands.shell.onecmd_plus_hooks(command)
        assert commands.shell.command_status == 0
        assert expected in commands.output.getvalue()


class CommandFixture:
    """Use real services and storage behind cmd2 with deterministic browser/site boundaries."""

    def __init__(self, runner: RunnerFixture) -> None:
        self.runner: RunnerFixture = runner
        self.output: io.StringIO = io.StringIO()
        self.shell: AudreShell = AudreShell(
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

    def complete(self, line: str) -> tuple[str, ...]:
        """Exercise the actual cmd2 parser/completer wiring for one input line."""
        start = line.rfind(" ") + 1
        return self.shell.complete(line[start:], line, start, len(line)).to_strings()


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


def test_status_default_limit_order_and_filters(commands: CommandFixture) -> None:
    """Show the newest ten matching runs and honor a larger requested limit."""
    lifecycle = AuditLifecycle(EventWriter(commands.runner.database, SecretRedactor()))
    now = datetime.now(UTC)
    identifiers = []
    for index in range(23):
        run = lifecycle.start_run(
            "selected" if index < 22 else "other",
            "test",
            1,
            "test",
            "owner",
            now + timedelta(seconds=index),
        )
        identifiers.append(str(run.id.value))
    first = commands.command("status --profile selected")["data"]
    assert [run["id"] for run in first["runs"]] == identifiers[12:22][::-1]
    larger = commands.command("status --profile selected --limit 50")["data"]
    assert [run["id"] for run in larger["runs"]] == identifiers[:22][::-1]
    assert commands.command("status --limit 0")["status"] == "configuration"


@pytest.mark.parametrize("command", ["status", "records"])
def test_listing_human_pager_and_bypass(
    commands: CommandFixture,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    """Share paging in CLI/REPL while keeping JSON and noninteractive invocations unpaged."""
    commands.command("run default --non-interactive")
    commands.command("run default --non-interactive")
    commands.shell.defaults = InvocationOptions()
    pages: list[str] = []
    monkeypatch.setattr(commands.shell, "ppaged", pages.append)
    commands.shell.onecmd_plus_hooks(f"{command} --limit 1")
    assert len(pages) == 1 and pages[0]
    assert "next_cursor" not in pages[0]
    commands.shell.repl_active = True
    commands.shell.onecmd_plus_hooks(f"{command} --limit 1")
    assert len(pages) == 2 and pages[-1] == pages[0]
    for flags in ("--no-pager", "--non-interactive", "--json"):
        commands.shell.onecmd_plus_hooks(f"{command} --limit 1 {flags}")
    assert len(pages) == 2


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
    assert run["attempt_count"] == 4
    run_id = run["id"]
    logs = commands.events(f"logs --run {run_id} --limit 2")
    assert sum(record["type"] == "event" for record in logs) > 2
    assert logs[-1]["type"] == "end" and logs[-1]["data"]["resume_cursor"]
    export = commands.command(f"diagnostics export {run_id}")
    assert Path(export["data"]["path"]).is_file()
    assert commands.command("logs --since 2026-01-01")["status"] == "configuration"
    assert commands.shell.command_status == 2


def test_config_lists_details_settings_and_completion(commands: CommandFixture) -> None:
    """Expose all four inventories and resolved detail through the shared shell grammar."""
    for group, name in (
        ("sites", "reddit"),
        ("profiles", "default"),
        ("entities", "reddit_subreddits"),
        ("plans", "collect_reddit"),
    ):
        result = commands.command(f"config {group}")
        assert result["status"] == "success"
        assert name in {item["name"] for item in result["data"]["items"]}
        detail = commands.command(f"config {group} {name}")["data"]["items"]
        assert len(detail) == 1 and detail[0]["name"] == name
        assert name in commands.complete(f"config {group} ")
    plan = commands.command("config plans collect_reddit")["data"]["items"][0]
    assert plan["targets"] == ["https://www.reddit.com/r/GROUP/"]
    assert plan["steps"][0]["id"] == "collect"
    settings = commands.command("config settings")["data"]["settings"]
    assert settings["execution"]["max_workers"] == 4
    assert commands.command("config settings web")["data"]["settings"] == {"web": settings["web"]}
    for command in ("config profiles missing", "config sites missing", "config settings missing"):
        assert commands.command(command)["status"] == "configuration"
    assert all(site.calls == 0 for site in commands.runner.sites.values())


def test_config_reads_selected_directory_without_database_or_credentials(
    commands: CommandFixture,
    tmp_path: Path,
) -> None:
    """Settings inspection remains available with unavailable database and credential files."""
    root = tmp_path / "config-only"
    root.mkdir()
    (root / "audre.toml").write_text(
        '[database]\nurl = "postgresql://user:private-password@unavailable/db"\n'
        + "[web]\nport = 9123\n"
    )
    selected = shlex.quote(str(root))
    result = commands.command(
        f"config settings --config-dir {selected} --env-file /missing/credentials"
    )
    assert result["status"] == "success"
    assert "private-password" not in json.dumps(result)
    assert result["data"]["settings"]["web"]["port"] == 9123
    assert commands.command(f"config plans --config-dir {selected}")["data"]["items"] == []
    direct = subprocess.run(
        [
            sys.executable,
            "-m",
            "audre",
            "config",
            "settings",
            "web",
            "--config-dir",
            str(root),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(direct.stdout)["data"]["settings"]["web"]["port"] == 9123
    commands.shell.defaults = InvocationOptions()
    commands.output.seek(0)
    commands.output.truncate()
    commands.shell.onecmd_plus_hooks("config plans collect_reddit")
    assert "targets = [" in commands.output.getvalue()
    assert "https://www.reddit.com/r/GROUP/" in commands.output.getvalue()
    assert "[[steps]]" in commands.output.getvalue()


def test_run_and_validate_select_plans_and_targets(commands: CommandFixture) -> None:
    """The public command grammar narrows execution and completes exact configured targets."""
    target = "https://www.reddit.com/r/GROUP/"
    selection = f"default --plan collect_reddit --target {target}"
    assert commands.command(f"validate {selection}")["data"]["plans"] == ["collect_reddit"]
    multiple = commands.command(
        "validate default --plan collect_reddit --plan collect_facebook "
        + f"--target {target} --target https://www.facebook.com/groups/123/"
    )
    assert multiple["data"]["plans"] == ["collect_facebook", "collect_reddit"]
    result = commands.command(f"run {selection} --non-interactive")
    assert result["status"] == "succeeded"
    assert commands.runner.sites["reddit"].calls == 1
    assert commands.runner.sites["facebook"].calls == 0
    assert commands.complete("run default --plan collect_reddit --target ") == (target,)
    assert commands.command("run default --plan missing")["status"] == "configuration"
    assert commands.command("run default --target missing")["status"] == "configuration"


def test_records_page_through_run_publications_and_reject_changed_filters(
    commands: CommandFixture,
) -> None:
    """A completed run can be verified without a server or another collection."""
    run = commands.command("run default --non-interactive")["data"]["run"]["id"]["value"]
    selection = f"records --run {run} --limit 1"
    first = commands.command(selection)["data"]
    assert first["total_matches"] == 2 and len(first["records"]) == 1
    assert first["schemas"] and first["next_cursor"]
    second = commands.command(f"{selection} --cursor {first['next_cursor']}")["data"]
    assert second["next_cursor"] is None and second["next_after_publication"]
    records = first["records"] + second["records"]
    assert {item["record"]["entity"] for item in records} == {
        "facebook_groups",
        "reddit_subreddits",
    }
    assert all(item["record"]["payload"]["content"] == "Controlled post" for item in records)
    assert all(site.calls == 1 for site in commands.runner.sites.values())
    rejected = commands.command(
        f"{selection} --entity reddit_subreddits --cursor {first['next_cursor']}"
    )
    assert rejected["status"] == "configuration" and commands.shell.command_status == 2


def test_records_show_only_successful_plan_publications_in_a_failed_run(
    commands: CommandFixture,
) -> None:
    """Unchanged successful observations remain visible; old failed-plan data is excluded."""
    commands.command("run default --non-interactive")
    commands.runner.sites["reddit"].mode = "hard"
    result = commands.command("run default --non-interactive")
    assert result["status"] == "failed"
    run = result["data"]["run"]["id"]["value"]
    records = commands.command(f"records --run {run}")["data"]
    assert records["total_matches"] == 1
    assert records["records"][0]["record"]["entity"] == "facebook_groups"
    empty = commands.command(f"records --run {run} --entity reddit_subreddits")
    assert empty["status"] == "success" and empty["data"]["records"] == []


@pytest.mark.parametrize(
    "filters", ["--limit 0", "--since 2026-01-01", "--after-publication -1", "--record-id 0"]
)
def test_records_reject_invalid_filters(commands: CommandFixture, filters: str) -> None:
    """Invalid reads return a configuration failure rather than a misleading empty page."""
    assert commands.command(f"records {filters}")["status"] == "configuration"
    assert commands.shell.command_status == 2
    assert all(site.calls == 0 for site in commands.runner.sites.values())


def test_records_direct_cli_and_human_output_use_selected_installation(
    commands: CommandFixture,
) -> None:
    """Direct and interactive callers read the same committed data and complete payloads."""
    run = commands.command("run default --non-interactive")["data"]["run"]["id"]["value"]
    process = subprocess.run(
        [
            "audre",
            "records",
            "--run",
            run,
            "--config-dir",
            str(commands.runner.setup.paths.config_dir),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    page = json.loads(process.stdout)["data"]
    assert page["total_matches"] == 2
    commands.shell.defaults = InvocationOptions()
    human = commands.command(f"records --run {run}")
    assert commands.shell.command_status == 0
    assert human == {key: value for key, value in page.items() if key != "next_cursor"}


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
        del args
        raise RuntimeError("synthetic display failure")

    monkeypatch.setattr("audre.cli.event_output.EventOutput.scan", failed)
    result = commands.command("run default --non-interactive")
    assert result["status"] == "succeeded" and commands.shell.command_status == 0
    assert "synthetic display failure" in capsys.readouterr().err


@pytest.mark.parametrize(
    "username", ["Alice", "Alice+Alerts@Example.COM", '"Alice Smith"@example.com']
)
def test_password_stdin_grants_revocation_deletion_and_history(
    commands: CommandFixture, username: str
) -> None:
    password = " exact-password!^*123 "
    argument = shlex.quote(username)
    commands.shell.stdin = io.StringIO(password + "\n")
    assert (
        commands.command(f"users add {argument} --password-stdin --non-interactive")["status"]
        == "success"
    )
    users = UserService(commands.runner.database, commands.runner.setup.paths.config_dir)
    assert users.authenticate(username.lower(), password) is not None
    assert users.list()[0].entities == []
    assert commands.command(f"users grant {argument} reddit_subreddits")["status"] == "success"
    listed = commands.command("users list")
    assert listed["data"]["users"][0]["entities"] == ["reddit_subreddits"]
    assert commands.command(f"users revoke {argument} reddit_subreddits")["status"] == "success"
    commands.shell.stdin = io.StringIO("replacement-password!^*\n")
    assert commands.command(f"users passwd {argument} --password-stdin")["status"] == "success"
    assert users.authenticate(username, password) is None
    assert (
        commands.command(f"users delete {argument} --non-interactive")["status"] == "configuration"
    )
    assert users.list()
    assert (
        commands.command(f"users delete {argument} --yes --non-interactive")["status"] == "success"
    )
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

    def read_supplied_secret(prompt: str) -> str:
        """Return the next supplied password without prompting."""
        del prompt
        return next(supplied)

    monkeypatch.setattr(commands.shell, "read_secret", read_supplied_secret)
    assert commands.command("users add alice")["status"] == "configuration"
    users = UserService(commands.runner.database, commands.runner.setup.paths.config_dir)
    assert users.list() == []
    assert commands.command("users add alice")["status"] == "success"
    prompts: list[str] = []

    def decline(prompt: str, **kwargs: object) -> str:
        del kwargs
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
    assert commands.complete("users grant ") == ("alice",)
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


@pytest.mark.parametrize(
    "command",
    ["alias", "macro", "shortcuts", "run_script", "run_pyscript", "shell", "_relative_run_script"],
)
def test_removed_commands_are_unknown_and_absent_from_help(
    commands: CommandFixture, command: str
) -> None:
    """A removed command cannot dispatch or appear in command completion/help."""
    assert command not in commands.shell.get_all_commands()
    assert commands.command(f"{command} ignored")["status"] == "configuration"
    assert commands.shell.command_status == 2
    assert commands.shell.statement_parser.shortcuts == (("?", "help"),)


def test_help_and_history_remain_focused(commands: CommandFixture) -> None:
    """Help describes validation precisely and history cannot invoke a script editor."""
    commands.shell.onecmd_plus_hooks("?validate")
    assert "without executing" in commands.output.getvalue()
    assert "Validate or run" not in commands.output.getvalue()
    assert commands.command("history --edit")["status"] == "configuration"
    commands.shell.onecmd_plus_hooks("history --clear")
    assert not commands.shell.history


def test_editor_resolves_user_files_even_with_broken_config(
    commands: CommandFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Editing must repair bad TOML, honor installation/env overrides and pass literal paths."""
    root = tmp_path / "custom config"
    (root / "profiles").mkdir(parents=True)
    (root / "audre.toml").write_text("[broken")
    (root / "profiles" / "special.toml").write_text("broken too")
    env = tmp_path / "private credentials.env"
    commands.shell.defaults = InvocationOptions(
        machine=True,
        directories=DirectoryOverrides(config_dir=root),
        env_file=env,
    )
    assert "profiles/special.toml" in commands.complete("edit profiles/")
    assert "pyproject.toml" not in commands.complete("edit ")
    launches: list[list[str]] = []

    def launch(args: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        del check
        launches.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr("audre.cli.editor.subprocess.run", launch)
    monkeypatch.setenv("VISUAL", "visual-editor --wait")
    monkeypatch.setenv("EDITOR", "other-editor")
    assert commands.command("edit audre.toml")["status"] == "success"
    assert launches[-1] == ["visual-editor", "--wait", str(root / "audre.toml")]
    assert commands.command("edit .env --editor 'explicit-editor --wait'")["status"] == "success"
    assert launches[-1] == ["explicit-editor", "--wait", str(env)]
    assert env.stat().st_mode & 0o777 == 0o600
    assert commands.command("edit ../pyproject.toml")["status"] == "configuration"
    assert commands.command("edit audre.toml --non-interactive")["status"] == "configuration"
    (root / "profiles" / "escape.toml").symlink_to(env)
    assert "profiles/escape.toml" not in commands.complete("edit profiles/")
    assert commands.command("edit profiles/escape.toml")["status"] == "configuration"
    original = commands.runner.setup.paths.config_dir
    assert (
        commands.command(f"edit --config-dir {shlex.quote(str(original))} profiles/default.toml")[
            "status"
        ]
        == "success"
    )
    assert launches[-1][-1] == str(original / "profiles" / "default.toml")


def test_editor_failure_propagates_and_environment_fallback(
    commands: CommandFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Editor failure is a real CLI failure; shell syntax is never interpreted."""
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", "editor --wait")
    assert ConfigurationEditor.command() == ["editor", "--wait"]

    def failed_editor(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        """Report an editor failure without launching an external process."""
        del kwargs
        return subprocess.CompletedProcess(args, 7)

    monkeypatch.setattr(
        "audre.cli.editor.subprocess.run",
        failed_editor,
    )
    commands.shell.onecmd_plus_hooks("set editor 'session-editor --wait'")
    assert commands.shell.editor == "session-editor --wait"
    assert commands.command("edit audre.toml")["status"] == "error"
    assert commands.shell.command_status == 7


def test_completion_wires_config_names_static_filters_and_paths(
    commands: CommandFixture,
    tmp_path: Path,
) -> None:
    """Exercise every config-based selector through cmd2, including flags and subcommands."""
    for line in ("run ", "validate ", "login ", "status --profile ", "logs --profile "):
        assert "default" in commands.complete(line)
    assert set(commands.complete("login default ")) == {"facebook", "reddit"}
    for prefix in ("status", "logs"):
        assert "collect_reddit" in commands.complete(f"{prefix} --plan ")
        assert "reddit_subreddits" in commands.complete(f"{prefix} --entity ")
        assert "reddit" in commands.complete(f"{prefix} --site ")
        assert "failed" in commands.complete(f"{prefix} --outcome ")
    assert commands.complete("logs --plan collect_reddit --step ") == ("collect",)
    assert commands.complete("logs --plan collect_reddit --entity ") == ("reddit_subreddits",)
    assert commands.complete("logs --plan collect_reddit --site ") == ("reddit",)
    assert "hard_failure" in commands.complete("logs --category ")
    assert "reddit_subreddits" in commands.complete("users grant alice ")
    root = tmp_path / "other"
    (root / "profiles").mkdir(parents=True)
    (root / "profiles" / "different.toml").write_text('name = "different"\nplans = []\n')
    assert commands.complete(f"run --config-dir {root} ") == ("different",)
    assert commands.complete("run ") == ("default",)
    directory = tmp_path / "path-directory"
    directory.mkdir()
    file = tmp_path / "path-file"
    file.touch()
    for option in ("config", "data", "state", "cache"):
        choices = commands.complete(f"run --{option}-dir {tmp_path}/path-")
        assert any("path-directory" in value for value in choices)
        assert not any("path-file" in value for value in choices)
    assert any(
        "path-file" in value for value in commands.complete(f"run --env-file {tmp_path}/path-")
    )


def test_completion_retains_historical_names_and_scopes_execution_ids(
    commands: CommandFixture,
) -> None:
    """Deleted config remains discoverable through bounded historical completion."""
    commands.command("run default --non-interactive")
    run = commands.command("status")["data"]["runs"][0]
    run_id = run["id"]
    reddit = next(
        attempt
        for attempt in run["attempts"]
        if attempt["plan"] == "collect_reddit" and attempt["target"]
    )
    reddit_ids = {
        attempt["id"] for attempt in run["attempts"] if attempt["plan"] == "collect_reddit"
    }
    root = commands.runner.setup.paths.config_dir
    (root / "profiles" / "default.toml").unlink()
    (root / "plans" / "collect_reddit.toml").unlink()
    assert commands.complete("run ") == ()
    assert "default" in commands.complete("status --profile ")
    assert "default" in commands.complete("logs --profile ")
    for prefix in ("status", "logs"):
        assert run_id in commands.complete(f"{prefix} --run ")
        assert "collect_reddit" in commands.complete(f"{prefix} --run {run_id} --plan ")
        assert (
            set(commands.complete(f"{prefix} --run {run_id} --plan collect_reddit --attempt "))
            == reddit_ids
        )
        assert commands.complete(f"{prefix} --profile nonexistent --run ") == ()
    assert run_id in commands.complete("diagnostics export ")
    assert "collect" in commands.complete(f"logs --attempt {reddit['id']} --step ")
    assert "attempt.completed" in commands.complete(f"logs --attempt {reddit['id']} --operation ")
    assert commands.complete(f"logs --attempt {reddit['id']} --site ") == ("reddit",)
    choices = commands.shell.completion_names("runs", {}, historical=True)
    assert any(
        "default" in item.display_meta and "succeeded" in item.display_meta
        for item in choices.items
    )


def test_completion_does_not_create_storage(commands: CommandFixture, tmp_path: Path) -> None:
    """Offering choices must not initialize a missing database or resolve dotenv credentials."""
    config = tmp_path / "uninitialized"
    config.mkdir()
    (config / "audre.toml").write_text("")
    data = tmp_path / "empty-data"
    data.mkdir()
    assert commands.complete(f"status --config-dir {config} --data-dir {data} --run ") == ()
    assert not list(data.iterdir())
    assert commands.complete(f"run --env-file {tmp_path}/absent ") == ("default",)


def test_data_commands_confirm_preview_and_preserve_history(
    commands: CommandFixture, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Direct and REPL dispatch share preview, confirmation, JSON and cancellation behavior."""
    commands.command("run default --non-interactive")
    history = commands.command("status")["data"]["runs"]
    users = UserService(commands.runner.database, commands.runner.setup.paths.config_dir)
    users.add("reader", "fixture-password")
    users.grant("reader", "reddit_subreddits")
    inventory = commands.command("data list")["data"]["data_entities"]
    assert {item["entity"] for item in inventory} == {"facebook_groups", "reddit_subreddits"}
    before = commands.command("data show reddit_subreddits")["data"]["data_summary"]
    assert before["counts"]["records"] == 1
    assert (
        commands.command("data clear reddit_subreddits --non-interactive")["status"]
        == "configuration"
    )
    assert commands.shell.command_status == 2
    assert commands.command("data show reddit_subreddits")["data"]["data_summary"] == before
    commands.shell.stdin = TerminalInput()

    def decline(prompt: str, **kwargs: object) -> str:
        del kwargs, prompt
        preview = capsys.readouterr().err
        assert "reddit_subreddits" in preview and "1 records" in preview
        assert "all profiles" in preview
        return ""

    monkeypatch.setattr(commands.shell, "read_input", decline)
    assert commands.command("data clear reddit_subreddits")["status"] == "cancelled"
    assert commands.shell.command_status == 130

    def approve(prompt: str, **kwargs: object) -> str:
        del kwargs, prompt
        assert "1 records" in capsys.readouterr().err
        return "yes"

    monkeypatch.setattr(commands.shell, "read_input", approve)
    result = commands.command("data clear reddit_subreddits")
    assert result["status"] == "success" and commands.shell.command_status == 0
    assert result["data"]["cleared_data"] == before
    assert (
        commands.command("data show reddit_subreddits")["data"]["data_summary"]["counts"]["records"]
        == 0
    )
    assert commands.command("status")["data"]["runs"] == history
    assert users.list()[0].entities == ["reddit_subreddits"]
    assert (
        commands.command("data show facebook_groups")["data"]["data_summary"]["counts"]["records"]
        == 1
    )
    assert (
        commands.command("data clear facebook_groups --yes --non-interactive")["status"]
        == "success"
    )
    assert commands.command("data show missing")["status"] == "configuration"


def test_data_clear_rejects_active_collection(commands: CommandFixture) -> None:
    """The run is registered before callbacks and collection begin, including with no attempts."""
    commands.command("run default --non-interactive")
    result: list[str] = []

    def on_started(run: object) -> None:
        del run
        result.append(commands.command("data clear reddit_subreddits --yes")["status"])
        assert commands.shell.command_status == 4

    commands.runner.service.run("default", on_started=on_started)
    assert result == ["ownership_unavailable"]
    assert DataService(commands.runner.database).show("reddit_subreddits").counts.records == 1


def test_new_collection_cannot_register_during_clear(
    commands: CommandFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A collector must acquire the clear/publication gate before registering or reading feeds."""
    publication = Ownership.publication

    def immediate(
        ownership: Ownership,
        entities: Sequence[str],
        timeout: float = 30,
        cancellation: Cancellation | None = None,
    ) -> AbstractContextManager[None]:
        del timeout
        return publication(ownership, entities, timeout=0, cancellation=cancellation)

    with publication(Ownership(commands.runner.database), ["reddit_subreddits"]):
        monkeypatch.setattr(Ownership, "publication", immediate)
        with pytest.raises(OwnershipUnavailable):
            commands.runner.service.run("default")
    assert all(site.calls == 0 for site in commands.runner.sites.values())
    assert commands.command("status")["data"]["runs"] == []


def test_data_target_selection_and_cancelled_input(
    commands: CommandFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Target arguments reach the service, and interrupted confirmation preserves stored data."""
    commands.command("run default --non-interactive")
    alias = "https://www.reddit.com/r/GROUP/"
    scoped = commands.command(f"data show reddit_subreddits --target {alias}")["data"][
        "data_summary"
    ]
    commands.shell.stdin = TerminalInput()

    def interrupted(prompt: str, **kwargs: object) -> str:
        del kwargs, prompt
        raise EOFError

    monkeypatch.setattr(commands.shell, "read_input", interrupted)
    assert (
        commands.command(f"data clear reddit_subreddits --target {alias}")["status"] == "cancelled"
    )
    assert commands.shell.command_status == 130
    assert (
        commands.command(f"data show reddit_subreddits --target {alias}")["data"]["data_summary"]
        == scoped
    )
    result = commands.command(
        f"data clear reddit_subreddits --target {alias} --yes --non-interactive"
    )
    assert result["status"] == "success" and result["data"]["cleared_data"] == scoped


def test_data_completion_uses_canonical_targets_and_selected_installation(
    commands: CommandFixture, tmp_path: Path
) -> None:
    """Exercise actual tab completion after configuration and diagnostic history disappear."""
    from sqlalchemy import delete
    from audre.storage.tables import EventRow, RunRow
    from .test_retrieval_tracking import TrackingFixture

    assert "data" in commands.complete("da")
    assert set(commands.complete("data ")) == {"list", "show", "clear"}
    commands.command("run default --non-interactive")
    empty = TrackingFixture(commands.runner.database, entity="empty_discussion", community="empty")
    empty.publish(empty.collection(empty=True))
    service = DataService(commands.runner.database)
    targets = service.show("reddit_subreddits").targets
    root = commands.runner.setup.paths.config_dir
    (root / "entities" / "reddit_subreddits.toml").unlink()
    (root / "plans" / "collect_reddit.toml").unlink()
    with commands.runner.database.transaction() as session:
        session.execute(delete(EventRow))
        session.execute(delete(RunRow))
    for operation in ("show", "clear"):
        assert "reddit_subreddits" in commands.complete(f"data {operation} ")
        assert commands.complete(f"data {operation} reddit") == ("reddit_subreddits",)
        choices = commands.complete(f"data {operation} reddit_subreddits --target ")
        assert set(choices) == set(targets)
        assert not any("facebook" in target for target in choices)
        assert "--json" in commands.complete(f"data {operation} reddit_subreddits --")
        assert commands.complete(f"data {operation} missing --target ") == ()
        assert set(targets) == set(
            commands.complete(f"data {operation} --config-dir {root} reddit_subreddits --target ")
        )
    assert "--yes" in commands.complete("data clear reddit_subreddits --")
    for operation in ("show", "clear"):
        assert commands.complete(f"data {operation} empty_discussion --target ") == (
            empty.scope.target,
        )
    for entity, alias, canonical in (
        ("reddit_subreddits", "https://www.reddit.com/r/GROUP/", targets[0]),
        ("empty_discussion", empty.scope.target.rstrip("/"), empty.scope.target),
    ):
        result = commands.command(f"data show {entity} --target {alias}")
        assert result["status"] == "success"
        assert result["data"]["data_summary"]["target"] == canonical
    absent = tmp_path / "empty-data"
    assert commands.complete(f"data show --data-dir {absent} ") == ()
    assert not absent.exists()


def test_data_human_output(commands: CommandFixture) -> None:
    """Readable data inspection displays the same counts and scope as JSON."""
    commands.command("run default --non-interactive")
    commands.shell.defaults = InvocationOptions()
    for command, expected in (
        ("data list", "reddit_subreddits: 1 records"),
        ("data show reddit_subreddits", "Last collection at:"),
        ("data clear reddit_subreddits --yes", "Collected data cleared:"),
    ):
        commands.output.seek(0)
        commands.output.truncate()
        commands.shell.onecmd_plus_hooks(command)
        assert commands.shell.command_status == 0
        assert expected in commands.output.getvalue()


def test_targeted_status_displays_details_evidence_and_log_commands(
    commands: CommandFixture,
) -> None:
    """Specific selections expand; overview stays concise and notices remain visible."""
    commands.runner.sites["reddit"].mode = "hard"
    commands.command("run default --non-interactive")
    run = commands.command("status")["data"]["runs"][0]
    failed = next(attempt for attempt in run["attempts"] if attempt["outcome"] == "failed")
    targeted = commands.command(f"status --attempt {failed['id']}")["data"]["runs"][0]
    assert targeted["attempt_count"] == 1
    assert targeted["attempts"][0]["latest_error"]["message"]
    assert "latest_event" not in run
    commands.shell.defaults = InvocationOptions(
        directories=DirectoryOverrides(config_dir=commands.runner.setup.paths.config_dir)
    )
    commands.output.seek(0)
    commands.output.truncate()
    commands.shell.onecmd_plus_hooks(f"status --run {run['id']}")
    text = commands.output.getvalue()
    for value in (
        "Started:",
        "Finished:",
        "Elapsed:",
        "Entities:",
        "Recorded retries:",
        "Latest recorded activity:",
        "Latest recorded error:",
        f"audre logs --attempt {failed['id']}",
        "--config-dir",
    ):
        assert value in text
    commands.output.seek(0)
    commands.output.truncate()
    commands.shell.onecmd_plus_hooks("status")
    assert "Started:" not in commands.output.getvalue()
