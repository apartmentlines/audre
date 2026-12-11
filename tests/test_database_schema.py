"""Verify explicit schema upgrades, non-mutating inspection and fail-fast startup checks."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import URL, inspect, text

from audre.cli.options import InvocationOptions
from audre.cli.shell import AudreShell
from audre.config.initialize import Initializer
from audre.config.paths import DirectoryOverrides, PathResolver
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database
from audre.storage.locks import FileLease
from audre.storage.schema import DatabaseSchema
from audre.storage.tables import EntityRow


class SchemaFixture:
    """Own an isolated configured installation and invoke real CLI/REPL command definitions."""

    def __init__(self, directory: Path) -> None:
        self.overrides: DirectoryOverrides = DirectoryOverrides(config_dir=directory / "config")
        Initializer().initialize(self.overrides)
        setup = PathResolver().resolve(self.overrides)
        self.config: Path = setup.paths.config_dir
        self.database: Database = Database(setup.paths.database_url(setup.settings))
        self.output: io.StringIO = io.StringIO()
        self.shell: AudreShell = AudreShell(
            InvocationOptions(directories=self.overrides, machine=True, non_interactive=True),
            stdin=io.StringIO(),
            stdout=self.output,
        )

    def execute(self, invocation: str) -> dict[str, Any]:
        """Capture one JSON envelope without granting interactive approval."""
        self.output.seek(0)
        self.output.truncate()
        self.shell.onecmd_plus_hooks(invocation)
        return json.loads(self.output.getvalue())

    def older(self) -> None:
        """Keep actual older tables and retained data for an upgrade exercise."""
        with self.database.engine.begin() as connection:
            config = self.database.migration_config()
            config.attributes["connection"] = connection
            command.downgrade(config, "0007")
        with self.database.transaction() as session:
            session.add(EntityRow(name="retained"))


def test_explicit_upgrade_preserves_data_and_removed_configuration(tmp_path: Path) -> None:
    fixture = SchemaFixture(tmp_path)
    try:
        fixture.older()
        (fixture.config / "profiles/default.toml").unlink()
        before = {
            path.relative_to(fixture.config): path.read_bytes()
            for path in fixture.config.rglob("*")
            if path.is_file()
        }
        status = fixture.execute("db status")
        assert fixture.shell.command_status == 2
        assert status["status"] == "upgrade_required"
        assert status["data"]["current_revisions"] == ["0007"]
        assert status["data"]["pending_migrations"][0]["revision"] == "0008"
        result = fixture.execute("db upgrade --non-interactive")
        assert fixture.shell.command_status == 0
        assert result["status"] == "success"
        assert result["data"]["migrations"] == status["data"]["pending_migrations"]
        assert fixture.execute("db status")["status"] == "current"
        assert fixture.shell.command_status == 0
        assert fixture.execute("db upgrade")["data"]["migrations"] == []
        assert {
            path.relative_to(fixture.config): path.read_bytes()
            for path in fixture.config.rglob("*")
            if path.is_file()
        } == before
        with fixture.database.read() as session:
            assert session.get(EntityRow, "retained") is not None
        assert "db" in fixture.shell.get_all_commands()
    finally:
        fixture.database.close()


def test_status_leaves_missing_database_and_directories_absent(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    path = tmp_path / "absent" / "database.sqlite3"
    (config / "audre.toml").write_text(f'[database]\nurl = "sqlite:///{path}"\n')
    invocation = [
        sys.executable,
        "-m",
        "audre",
        "db",
        "status",
        "--config-dir",
        str(config),
        "--json",
    ]
    result = subprocess.run(invocation, capture_output=True, text=True, check=False, timeout=15)
    assert result.returncode == 2
    assert json.loads(result.stdout)["data"]["state"] == "uninitialized"
    assert not path.parent.exists()
    invocation[4] = "upgrade"
    upgraded = subprocess.run(
        [*invocation, "--non-interactive"], capture_output=True, text=True, check=False, timeout=15
    )
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    assert path.is_file() and path.stat().st_mode & 0o777 == 0o600
    assert list(config.iterdir()) == [config / "audre.toml"]


@pytest.mark.parametrize(
    "invocation",
    [
        "run default",
        "status",
        "data list",
        "backup",
        "diagnostics cleanup --yes",
        "search sync",
        "web serve",
        "mcp serve --no-auth",
        "login default reddit",
    ],
)
def test_outdated_schema_blocks_commands_before_runtime_work(
    tmp_path: Path, invocation: str
) -> None:
    fixture = SchemaFixture(tmp_path)
    try:
        fixture.older()
        result = fixture.execute(invocation)
        assert fixture.shell.command_status == 2
        assert result["status"] == "configuration"
        assert "audre db upgrade" in result["data"]["message"]
        with fixture.database.read() as session:
            assert session.scalar(text("SELECT version_num FROM alembic_version")) == "0007"
            assert session.scalar(text("SELECT count(*) FROM runs")) == 0
            assert session.scalar(text("SELECT count(*) FROM events")) == 0
            assert session.get(EntityRow, "retained") is not None
    finally:
        fixture.database.close()


@pytest.mark.parametrize("damage", ["unknown_revision", "missing_revision"])
def test_upgrade_rejects_untrusted_metadata(tmp_path: Path, damage: str) -> None:
    fixture = SchemaFixture(tmp_path)
    try:
        with fixture.database.transaction() as session:
            session.add(EntityRow(name="retained"))
            session.execute(
                text(
                    "UPDATE alembic_version SET version_num = 'unknown'"
                    if damage == "unknown_revision"
                    else "DELETE FROM alembic_version"
                )
            )
        assert fixture.execute("db status")["status"] == "incompatible"
        result = fixture.execute("db upgrade")
        assert fixture.shell.command_status == 2
        assert result["status"] == "configuration"
        with fixture.database.read() as session:
            assert session.get(EntityRow, "retained") is not None
            assert session.scalar(text("SELECT version_num FROM alembic_version")) == (
                "unknown" if damage == "unknown_revision" else None
            )
    finally:
        fixture.database.close()


def test_competing_upgrade_is_declined_then_succeeds(tmp_path: Path) -> None:
    fixture = SchemaFixture(tmp_path)
    try:
        fixture.older()
        path = Path(fixture.database.engine.url.database or "")
        with FileLease(path, existing_file=True):
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "audre",
                    "db",
                    "upgrade",
                    "--config-dir",
                    str(fixture.config),
                    "--non-interactive",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
        assert result.returncode == 4
        assert json.loads(result.stdout)["status"] == "ownership_unavailable"
        assert DatabaseSchema(fixture.database).status().current_revisions == ["0007"]
        assert fixture.execute("db upgrade")["status"] == "success"
    finally:
        fixture.database.close()


def test_unversioned_unrelated_database_is_not_bootstrapped(tmp_path: Path) -> None:
    database = Database(URL.create("sqlite", database=str(tmp_path / "unrelated.sqlite3")))
    try:
        with database.transaction() as session:
            session.execute(text("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)"))
        schema = DatabaseSchema(database)
        assert schema.status().state == "incompatible"
        with pytest.raises(ConfigurationError, match="no migration revision"):
            schema.upgrade()
        assert inspect(database.engine).get_table_names() == ["unrelated"]
    finally:
        database.close()
