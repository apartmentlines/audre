"""Rehearse real initialization, repeated setup, packaged templates and cmd2 dispatch."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

from sqlalchemy import select

from audre.cli.options import InvocationOptions
from audre.cli.shell import AudreShell
from audre.config.entities import EntityLoader
from audre.config.initialize import Initializer
from audre.config.loader import ConfigurationLoader
from audre.config.paths import DirectoryOverrides, PathResolver
from audre.storage.database import Database
from audre.storage.tables import EntityRow, UserRow


def test_initializer_generates_parsable_complete_templates(tmp_path: Path) -> None:
    """A clean installation has definitions but no users, targets or collected data."""
    result = Initializer().initialize()
    config = Path(result.paths["config"])
    assert len(result.created) == 7
    assert result.database_initialized
    loader = ConfigurationLoader(config)
    profile = loader.profile("default")
    assert profile.plans == ["collect_facebook", "collect_reddit"]
    for site, entity in (("facebook", "facebook_groups"), ("reddit", "reddit_subreddits")):
        plan = loader.plan(f"collect_{site}")
        assert plan.entities == [entity] and plan.targets == []
        assert plan.requires_targets and plan.steps[0].inputs["targets"] == "$plan.targets"
        assert EntityLoader(config).load(entity).identity.include_target
    setup = PathResolver().resolve()
    assert setup.paths.data_dir == tmp_path / "data" / "audre"
    assert setup.settings.paths.data_dir == setup.paths.data_dir
    assert setup.settings.models.provider is None and setup.settings.mcp.public_base_url is None
    assert setup.settings.browser.identity_mode == "host"
    database = Database(setup.paths.database_url(setup.settings))
    try:
        with database.read() as session:
            assert list(session.scalars(select(UserRow))) == []
            assert list(session.scalars(select(EntityRow))) == []
    finally:
        database.close()
    assert (setup.paths.data_dir / "audre.sqlite3").stat().st_mode & 0o777 == 0o600
    assert config.stat().st_mode & 0o777 == 0o700
    assert (config / "audre.toml").stat().st_mode & 0o777 == 0o600


def test_repeated_init_preserves_edits_data_and_saved_paths(tmp_path: Path) -> None:
    """The config directory alone rediscovers a custom setup without replacing edits."""
    config = tmp_path / "custom config"
    overrides = DirectoryOverrides(
        config_dir=config,
        data_dir=tmp_path / "custom data",
        state_dir=tmp_path / "custom state",
        cache_dir=tmp_path / "custom cache",
    )
    initial = Initializer().initialize(overrides)
    template = config / "profiles" / "default.toml"
    template.write_text('name = "default"\nplans = []\npacing = "fast"\n')
    credential_file = config / ".env"
    credential_file.write_text("OPENAI_API_KEY=private-value\n")
    setup = PathResolver().resolve(DirectoryOverrides(config_dir=config))
    database = Database(setup.paths.database_url(setup.settings))
    try:
        with database.transaction() as session:
            session.add(EntityRow(name="retained"))
        repeated = Initializer().initialize(DirectoryOverrides(config_dir=config))
        assert not repeated.created and len(repeated.preserved) == 7
        assert repeated.paths == initial.paths
        with database.read() as session:
            assert session.get(EntityRow, "retained") is not None
    finally:
        database.close()
    assert ConfigurationLoader(config).profile("default").pacing == "fast"
    assert credential_file.read_text() == "OPENAI_API_KEY=private-value\n"


def test_existing_explicit_database_is_used(tmp_path: Path) -> None:
    """Existing database configuration never silently falls back to data-dir SQLite."""
    config = tmp_path / "existing"
    config.mkdir()
    explicit = tmp_path / "explicit.sqlite3"
    (config / "audre.toml").write_text(f'[database]\nurl = "sqlite:///{explicit}"\n')
    result = Initializer().initialize(DirectoryOverrides(config_dir=config))
    assert explicit.exists()
    assert not (Path(result.paths["data"]) / "audre.sqlite3").exists()


def test_direct_command_flags_json_help_and_errors(tmp_path: Path) -> None:
    """Installed direct commands use cmd2 definitions and distinguish parse failures."""
    command = [sys.executable, "-m", "audre"]
    result = subprocess.run(
        [*command, "init", "--config-dir", str(tmp_path / "custom"), "--json", "--non-interactive"],
        capture_output=True,
        text=True,
        check=True,
    )
    envelope = json.loads(result.stdout)
    assert envelope["status"] == "success" and envelope["schema_version"] == 1
    assert envelope["data"]["database_initialized"]
    error = subprocess.run(
        [*command, "init", "--invalid", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert error.returncode == 2
    assert json.loads(error.stdout)["status"] == "configuration"
    help_result = subprocess.run(
        [*command, "init", "--help"], capture_output=True, text=True, check=True
    )
    assert "--config-dir" in help_result.stdout and "--debug" in help_result.stdout
    unattended = subprocess.run(
        [*command, "--non-interactive"], capture_output=True, text=True, check=False
    )
    assert unattended.returncode == 2


def test_shell_reuses_commands_without_leaking_options(tmp_path: Path) -> None:
    """Successive commands return to shell defaults after an explicit override."""
    output = io.StringIO()
    shell = AudreShell(
        InvocationOptions(
            directories=DirectoryOverrides(config_dir=tmp_path / "default"), machine=True
        ),
        stdin=io.StringIO(),
        stdout=output,
    )
    shell.onecmd_plus_hooks(f"init --config-dir {tmp_path / 'alternate'}")
    assert shell.command_status == 0
    first = json.loads(output.getvalue())
    output.seek(0)
    output.truncate()
    shell.onecmd_plus_hooks("init")
    assert shell.command_status == 0
    second = json.loads(output.getvalue())
    assert first["data"]["paths"]["config"] == str(tmp_path / "alternate")
    assert second["data"]["paths"]["config"] == str(tmp_path / "default")
    output.seek(0)
    output.truncate()
    shell.onecmd_plus_hooks("help init")
    assert "--env-file" in output.getvalue()
    assert shell.onecmd_plus_hooks("exit")
