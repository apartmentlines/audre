"""Verify actual local serving, CLI/shell dispatch and installation lifecycle."""

from __future__ import annotations

from collections.abc import Callable
import io
import json
from pathlib import Path
import selectors
import signal
import socket
import subprocess
import sys
from urllib.request import urlopen

import pytest
from alembic.script import ScriptDirectory

from audre.cli.options import InvocationOptions
from audre.cli.shell import AudreShell
from audre.config.initialize import Initializer
from audre.config.paths import DirectoryOverrides, PathResolver, Setup
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database
from audre.web.service import WebService


@pytest.fixture
def installation(tmp_path: Path) -> Setup:
    """Initialize a disposable real installation through the documented mechanism."""
    directories = DirectoryOverrides(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        cache_dir=tmp_path / "cache",
    )
    Initializer().initialize(directories)
    return PathResolver().resolve(directories)


class WebProcess:
    """Own a single test server subprocess and always release its socket/process."""

    def __init__(self, setup: Setup, cwd: Path) -> None:
        self.process: subprocess.Popen[bytes] = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "audre",
                "web",
                "serve",
                "--config-dir",
                str(setup.paths.config_dir),
                "--non-interactive",
                "--json",
            ],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def started(self) -> dict[str, object]:
        """Wait on actual startup output rather than guessing readiness with a sleep."""
        assert self.process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            assert selector.select(15), "server did not report startup"
        return json.loads(self.process.stdout.readline())

    def stop(self) -> tuple[str, str]:
        """Request normal Ctrl-C shutdown, using a kill only for failed-test cleanup."""
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)
        try:
            stdout, stderr = self.process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.communicate(timeout=5)
            raise
        return stdout.decode(), stderr.decode()


def test_real_cli_listener_assets_and_shutdown(installation: Setup, tmp_path: Path) -> None:
    """A real CLI serves local HTML/assets outside the repo and releases its port on Ctrl-C."""
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    config = installation.paths.config_dir / "audre.toml"
    config.write_text(config.read_text().replace("port = 8001", f"port = {port}"))
    server = WebProcess(installation, tmp_path)
    try:
        output = server.started()
        assert output["status"] == "starting"
        data = output["data"]
        assert isinstance(data, dict) and data["connection_url"] == f"http://127.0.0.1:{port}/"
        with urlopen(str(data["connection_url"]), timeout=10) as response:
            html = response.read().decode()
            assert response.status == 200 and "No matching records" in html
            assert "Facebook groups" in html and response.headers["Cache-Control"] == "no-store"
        with urlopen(f"http://127.0.0.1:{port}/static/web.css", timeout=10) as response:
            assert response.status == 200 and b"--accent" in response.read()
    finally:
        stdout, stderr = server.stop()
    assert server.process.returncode == 0, (stdout, stderr)
    assert "Traceback" not in stderr
    with socket.socket() as check:
        check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        check.bind(("127.0.0.1", port))


def test_occupied_port_is_a_clear_cli_failure(installation: Setup, tmp_path: Path) -> None:
    """Binding failure never prints a successful connection announcement."""
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        config = installation.paths.config_dir / "audre.toml"
        config.write_text(config.read_text().replace("port = 8001", f"port = {port}"))
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "audre",
                "web",
                "serve",
                "--config-dir",
                str(installation.paths.config_dir),
                "--json",
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    assert result.returncode == 2
    output = json.loads(result.stdout)
    assert output["status"] == "configuration" and "already in use" in output["data"]["message"]
    assert "connection_url" not in output["data"]


def test_missing_database_is_not_created(installation: Setup) -> None:
    """Serving refuses uninitialized storage before SQLite can create an empty file."""
    path = installation.paths.data_dir / "audre.sqlite3"
    path.unlink()
    database = Database(installation.paths.database_url(installation.settings))
    try:
        with pytest.raises(ConfigurationError, match="file does not exist; initialization"):
            WebService(installation, database)
        assert not path.exists()
    finally:
        database.close()


def test_stale_database_requires_explicit_upgrade(
    installation: Setup, migration_scripts: ScriptDirectory
) -> None:
    """The web lifecycle never runs migrations implicitly."""
    database = Database(installation.paths.database_url(installation.settings))
    required = migration_scripts.get_current_head()
    try:
        with database.transaction() as session:
            session.connection().exec_driver_sql("UPDATE alembic_version SET version_num = '0006'")
        with pytest.raises(ConfigurationError) as error:
            WebService(installation, database)
        assert str(error.value) == (
            f"Database upgrade required (current revision: 0006; required: {required}). "
            + "Run audre init with the same directory flags to apply pending database migrations"
        )
        with database.read() as session:
            assert (
                session.connection()
                .exec_driver_sql("SELECT version_num FROM alembic_version")
                .scalar()
                == "0006"
            )
    finally:
        database.close()


@pytest.mark.parametrize("missing_table", [False, True])
def test_database_without_migration_metadata_is_identified(
    installation: Setup, missing_table: bool
) -> None:
    """Absent revision metadata is reported without treating an existing schema as outdated."""
    database = Database(installation.paths.database_url(installation.settings))
    try:
        with database.transaction() as session:
            statement = (
                "DROP TABLE alembic_version" if missing_table else "DELETE FROM alembic_version"
            )
            session.connection().exec_driver_sql(statement)
        with pytest.raises(ConfigurationError, match="no migration revision recorded") as error:
            WebService(installation, database)
        assert "initialization cannot be verified" in str(error.value)
        assert "audre init with the same directory flags" in str(error.value)
    finally:
        database.close()


def test_unrecognized_database_revision_is_not_reported_as_an_upgrade(
    installation: Setup, migration_scripts: ScriptDirectory
) -> None:
    """An unrecognized revision requires compatible code rather than a guessed upgrade."""
    database = Database(installation.paths.database_url(installation.settings))
    required = migration_scripts.get_current_head()
    try:
        with database.transaction() as session:
            session.connection().exec_driver_sql("UPDATE alembic_version SET version_num = '9999'")
        with pytest.raises(ConfigurationError) as error:
            WebService(installation, database)
        assert str(error.value) == (
            "Database revision 9999 is not recognized by this Audre version "
            + f"(required: {required}). "
            + "Use an Audre version that supports this database"
        )
        with database.read() as session:
            assert (
                session.connection()
                .exec_driver_sql("SELECT version_num FROM alembic_version")
                .scalar()
                == "9999"
            )
    finally:
        database.close()


def test_shell_dispatch_uses_service_and_remains_available(
    installation: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shell and direct commands use the same service and return control after shutdown."""
    observed: list[str] = []

    def run(service: WebService, starting: Callable[[], None] | None = None) -> None:
        """Replace only the blocking listener after real setup and application validation."""
        observed.append(service.address.origin)
        assert not service.app.debug
        assert starting is not None
        starting()

    monkeypatch.setattr(WebService, "run", run)
    output = io.StringIO()
    shell = AudreShell(
        InvocationOptions(
            directories=DirectoryOverrides(config_dir=installation.paths.config_dir), machine=True
        ),
        stdin=io.StringIO(),
        stdout=output,
    )
    shell.onecmd_plus_hooks("web serve --debug --non-interactive", add_to_history=False)
    assert shell.command_status == 0 and observed == ["http://127.0.0.1:8001"]
    assert json.loads(output.getvalue())["data"]["connection_url"] == "http://127.0.0.1:8001/"
    shell.onecmd_plus_hooks("help web", add_to_history=False)
    assert shell.command_status == 0
