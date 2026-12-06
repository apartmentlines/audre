"""Rehearse real initialization, repeated setup, packaged templates and cmd2 dispatch."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

from alembic import command
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import select

from audre.cli.options import InvocationOptions
from audre.cli.shell import AudreShell
from audre.config.entities import EntityLoader
from audre.config.initialize import Initializer
from audre.config.loader import ConfigurationLoader
from audre.config.paths import DirectoryOverrides, PathResolver
from audre.storage.database import Database
from audre.storage.tables import EntityRow, UserRow


def test_initializer_generates_parsable_complete_templates(
    tmp_path: Path, migration_scripts: ScriptDirectory
) -> None:
    """A clean installation has definitions but no users, targets or collected data."""
    result = Initializer().initialize()
    config = Path(result.paths["config"])
    assert len(result.created) == 7
    assert result.database_initialized
    assert result.database_update is not None
    assert result.database_update.previous_revisions == []
    assert result.database_update.current_revisions == sorted(migration_scripts.get_heads())
    assert [migration.revision for migration in result.database_update.migrations] == [
        revision.revision for revision in reversed(list(migration_scripts.walk_revisions()))
    ]
    assert result.next_steps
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


def test_repeated_init_preserves_edits_data_and_saved_paths(
    tmp_path: Path, migration_scripts: ScriptDirectory
) -> None:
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
        assert repeated.database_update is not None
        assert repeated.database_update.previous_revisions == sorted(migration_scripts.get_heads())
        assert repeated.database_update.current_revisions == sorted(migration_scripts.get_heads())
        assert repeated.database_update.migrations == []
        assert repeated.next_steps == []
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


def test_direct_command_flags_json_help_and_errors(
    tmp_path: Path, migration_scripts: ScriptDirectory
) -> None:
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
    assert envelope["data"]["database_update"]["previous_revisions"] == []
    assert envelope["data"]["database_update"]["current_revisions"] == sorted(
        migration_scripts.get_heads()
    )
    assert envelope["data"]["database_update"]["migrations"] == [
        {"revision": revision.revision, "description": revision.doc}
        for revision in reversed(list(migration_scripts.walk_revisions()))
    ]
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


@pytest.mark.parametrize(
    ("upgrade", "restore_file"),
    [(True, False), (False, False), (True, True), (False, True)],
)
def test_init_reports_only_the_work_performed(
    tmp_path: Path, migration_scripts: ScriptDirectory, upgrade: bool, restore_file: bool
) -> None:
    """Exercise database-only, configuration-only, combined and no-op calls on real schemas."""
    config = tmp_path / "existing"
    overrides = DirectoryOverrides(config_dir=config)
    Initializer().initialize(overrides)
    setup = PathResolver().resolve(overrides)
    database = Database(setup.paths.database_url(setup.settings))
    head = migration_scripts.get_current_head()
    try:
        if upgrade:
            with database.engine.begin() as connection:
                migration_config = database.migration_config()
                migration_config.attributes["connection"] = connection
                command.downgrade(migration_config, "0007")
        with database.transaction() as session:
            session.add(EntityRow(name="retained"))
        if restore_file:
            (config / "profiles" / "default.toml").unlink()
        original = (config / "audre.toml").read_bytes()
        output = io.StringIO()
        shell = AudreShell(
            InvocationOptions(directories=overrides), stdin=io.StringIO(), stdout=output
        )
        shell.onecmd_plus_hooks("init")
        assert shell.command_status == 0
        text = output.getvalue()
        assert "Initialization complete" not in text
        assert "Next steps" not in text
        assert "Configure targets" not in text
        if upgrade:
            assert f"Database upgraded from schema revision 0007 to {head}." in text
            assert "Applied database migrations:" in text
            for migration in migration_scripts.iterate_revisions("heads", "0007"):
                assert f"{migration.revision}: {migration.doc}" in text
            assert "Database initialized" not in text
        else:
            assert (
                f"Database schema already up to date (revision {head}); no migrations applied."
                in text
            )
            assert "Applied database migrations" not in text
        if restore_file:
            assert "Created 1 missing configuration file:" in text
            assert "Preserved 6 existing configuration files." in text
            assert (config / "profiles" / "default.toml").is_file()
        else:
            assert "Configuration: no files needed to be created." in text
            assert "Preserved 7 existing configuration files." in text
        assert ("Nothing to do." in text) == (not upgrade and not restore_file)
        assert (config / "audre.toml").read_bytes() == original
        with database.read() as session:
            assert session.get(EntityRow, "retained") is not None
            assert (
                session.connection()
                .exec_driver_sql("SELECT version_num FROM alembic_version")
                .scalar()
                == head
            )
    finally:
        database.close()


def test_fresh_init_reports_configuration_database_and_next_steps(
    tmp_path: Path, migration_scripts: ScriptDirectory
) -> None:
    """First-time initialization reports both operations and includes relevant setup guidance."""
    output = io.StringIO()
    shell = AudreShell(
        InvocationOptions(directories=DirectoryOverrides(config_dir=tmp_path / "fresh")),
        stdin=io.StringIO(),
        stdout=output,
    )
    shell.onecmd_plus_hooks("init")
    assert shell.command_status == 0
    text = output.getvalue()
    assert "Created 7 missing configuration files:" in text
    assert (
        f"Database initialized at schema revision {migration_scripts.get_current_head()}." in text
    )
    assert "Applied database migrations:" in text
    assert "Next steps:" in text
    assert "Nothing to do" not in text
