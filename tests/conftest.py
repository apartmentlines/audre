"""Isolate application paths and provide deterministic external boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from random import Random
import subprocess
import os
from typing import NoReturn

import pytest
from alembic.script import ScriptDirectory
from meilisearch._httprequests import HttpRequests
from sqlalchemy import URL

from audre.storage.database import Database
from audre.browser.session import BrowserSession


@dataclass
class ControlledClock:
    """A clock that advances only when a test requests it."""

    instant: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        """Return the controlled UTC instant."""
        return self.instant

    def advance(self, seconds: float) -> None:
        """Advance the instant by the requested number of seconds."""
        self.instant += timedelta(seconds=seconds)


@pytest.fixture(autouse=True)
def isolated_search_tests(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Permit real search transport only in explicitly opted-in live tests."""
    if request.node.get_closest_marker("live") and os.environ.get("AUDRE_TEST_MEILI") == "1":
        return

    def reject_request(*args: object, **kwargs: object) -> NoReturn:
        del args, kwargs
        pytest.fail("Mock/stub Meilisearch in tests; live search requires explicit opt-in")

    monkeypatch.setattr(HttpRequests, "send_request", reject_request)


@pytest.fixture(autouse=True)
def headless_browser_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject any automated browser launch or relaunch that could open a window."""
    launch = BrowserSession.launch

    def checked_launch(session: BrowserSession) -> None:
        assert session.headless, "Automated tests must launch browsers headlessly"
        launch(session)

    monkeypatch.setattr(BrowserSession, "launch", checked_launch)
    native_start = BrowserSession.start_native

    def checked_native_start(session: BrowserSession, url: str) -> subprocess.Popen[bytes]:
        assert "--headless" in session.native_command(
            url
        ), "Automated native browser tests must be headless"
        return native_start(session, url)

    monkeypatch.setattr(BrowserSession, "start_native", checked_native_start)


@pytest.fixture(autouse=True)
def isolated_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep configuration, data, sessions and caches out of the real installation."""
    for category in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.setenv(f"XDG_{category}_HOME", str(tmp_path / category.lower()))


@pytest.fixture
def migration_scripts() -> ScriptDirectory:
    """Inspect packaged migrations without depending on a particular schema head."""
    return ScriptDirectory(str(files("audre.storage").joinpath("migrations")))


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    """Return an isolated file suitable for real SQLite integration tests."""
    return tmp_path / "audre.sqlite3"


@pytest.fixture
def database(database_path: Path) -> Iterator[Database]:
    """Create a real SQLite schema exclusively through packaged migrations."""
    db = Database(URL.create("sqlite", database=str(database_path)))
    db.upgrade()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def clock() -> ControlledClock:
    """Return a fresh deterministic clock for each test."""
    return ControlledClock()


@pytest.fixture
def random_source() -> Random:
    """Return a reproducible independent random source."""
    return Random(0)


@pytest.fixture
def external_failure() -> ConnectionError:
    """Provide a controlled network failure for injected transports."""
    return ConnectionError("controlled transport failure")
