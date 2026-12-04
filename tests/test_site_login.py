"""Verify login routing, conservative site markers and private credential handling."""

from __future__ import annotations

from typing import override

import io
import json
import subprocess
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from playwright.sync_api import TimeoutError as BrowserTimeout
from sqlalchemy import select

from audre.browser.service import LoginService
from audre.browser.login import LoginAssistance
from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserSession, BrowserWorker
from audre.cli.options import InvocationOptions
from audre.cli.shell import AudreShell
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.diagnostics.events import EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Outcome
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.interfaces import Site
from audre.domain.registry import Registry
from audre.sites.facebook import Facebook
from audre.sites.login import FormLoginSite
from audre.sites.reddit import Reddit
from audre.sites.registry import Sites
from audre.storage.database import Database
from audre.storage.tables import EventRow
from audre.storage.locks import FileLease, OwnershipUnavailable


class MarkerBrowser:
    """Model positive, rejected and challenge pages without claiming live-site evidence."""

    def __init__(self, url: str, positive: bool = False) -> None:
        self.url: str = url
        self.positive: bool = positive
        self.submissions: int = 0

    def navigate(self, url: str) -> None:
        """Retain the requested fixture page."""
        self.url = url

    def visible(self, selector: str) -> bool:
        """Provide an explicit fixture authentication marker."""
        del selector
        return self.positive

    def wait_visible(self, selector: str, timeout_ms: float = 15_000) -> None:
        """Fail missing positive markers exactly as the browser facade does."""
        del selector, timeout_ms
        if not self.positive:
            raise BrowserTimeout("Fixture marker absent")

    def click(self, selector: str) -> None:
        """Count form submissions independently from navigation."""
        del selector
        self.submissions += 1

    def fill(self, selector: str, value: str, *, paced: bool = False) -> None:
        del paced, selector, value
        """Discard private fixture values immediately."""

    def text(self, selector: str) -> str:
        """Supply no private page content to diagnostics."""
        del selector
        return ""


class TerminalInput(io.StringIO):
    """Provide terminal detection for the interactive login command."""

    @override
    def isatty(self) -> bool:
        """Allow the interactive command to run against native headless fixtures."""
        return True


class RedirectingMarkerBrowser(MarkerBrowser):
    """Model an origin change while the positive-marker wait is in flight."""

    @override
    def wait_visible(self, selector: str, timeout_ms: float = 15_000) -> None:
        """A foreign account marker must not authenticate the original site."""
        self.url: str = "https://unrelated.example/"


class SiteFixture(BaseHTTPRequestHandler):
    """Serve public-form-shaped fixtures using persistent local cookies only."""

    def do_GET(self) -> None:
        """Render each site's expected form and positive account marker."""
        site = "facebook" if self.path.startswith("/facebook") else "reddit"
        accepted = self.path.endswith("/accept")
        authenticated = accepted or f"{site}=yes" in self.headers.get("Cookie", "")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if accepted:
            self.send_header("Set-Cookie", f"{site}=yes; Max-Age=3600; Path=/; SameSite=Lax")
        self.end_headers()
        if authenticated:
            content = (
                '<button aria-label="Account" role="button" hidden>Stale account control</button>'
                + '<div role="banner"><nav role="navigation"><div role="button">'
                + '<svg aria-label="Your profile" width="32" height="32"></svg>'
                + "</div></nav></div>"
                if site == "facebook"
                else '<shreddit-app user-logged-in="true">Account</shreddit-app>'
            )
        else:
            username, password = (
                ("email", "pass") if site == "facebook" else ("username", "password")
            )
            content = (
                '<svg aria-label="Your profile" width="32" height="32"></svg>'
                + f'<input name="{username}"><input name="{password}" type="password">'
                + f'<button name="login" type="submit" onclick="location.href=\'/{site}/accept\'">Log in</button>'
            )
        self.wfile.write(f"<html><body>{content}</body></html>".encode())

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Do not log fixture request contents."""


@pytest.fixture
def site_server() -> Iterator[str]:
    """Run public-shaped local fixtures without connecting to real accounts."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), SiteFixture)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("site", [Facebook(), Reddit()])
def test_site_login_positive_negative_and_challenge(site: FormLoginSite) -> None:
    """Missing forms/markers, rejected states and challenges never mean successful login."""
    browser = MarkerBrowser(site.home_url)
    assert not site.authenticated(browser)
    assert not site.login(browser, {})
    assert not site.login(browser, {"username": "fixture", "password": "fixture-secret"})
    assert browser.submissions == 0
    browser.positive = True
    assert site.authenticated(browser)
    browser.url = site.home_url.rstrip("/") + site.challenge_paths[0]
    assert not site.authenticated(browser)
    assert Sites.builtins().resolve(site.name).name == site.name
    assert not site.authenticated(RedirectingMarkerBrowser(site.home_url, positive=True))


def test_login_command_rejects_unattended_and_shares_shell_parser(tmp_path: Path) -> None:
    """Both command presentations reject unattended human login before browser creation."""
    del tmp_path
    Initializer().initialize()
    output = io.StringIO()
    shell = AudreShell(InvocationOptions(machine=True), stdin=io.StringIO(), stdout=output)
    shell.onecmd_plus_hooks("login default facebook --non-interactive")
    assert shell.command_status == 2
    assert "interactive terminal" in json.loads(output.getvalue())["data"]["message"]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "audre",
            "login",
            "default",
            "reddit",
            "--json",
            "--non-interactive",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "interactive terminal" in json.loads(result.stdout)["data"]["message"]
    help_result = subprocess.run(
        [sys.executable, "-m", "audre", "login", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--env-file" in help_result.stdout and "--debug" in help_result.stdout


def test_login_validates_before_browser_and_does_not_load_plans(tmp_path: Path) -> None:
    """Unknown profile/site fails early; selected plans and empty targets do not gate login."""
    del tmp_path
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    service = LoginService(setup, EventWriter(database, SecretRedactor()))
    try:
        with pytest.raises(ConfigurationError, match="file not found"):
            service.run("missing", "facebook", interactive=True)
        with pytest.raises(ConfigurationError, match="Unknown site"):
            service.run("default", "unknown", interactive=True)
    finally:
        database.close()


@pytest.fixture
def native_headless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Run the actual native binary with screenshot exit, holding the profile lease throughout."""
    native_command = BrowserSession.native_command
    opened: list[str] = []

    def headless_command(browser: BrowserSession, url: str) -> list[str]:
        with pytest.raises(OwnershipUnavailable):
            with FileLease(browser.directory / ".audre-owner.lock"):
                pytest.fail("Native browser storage must remain exclusively owned")
        opened.append(url)
        return [
            *native_command(browser, url)[:-1],
            "--headless",
            "--screenshot",
            str(tmp_path / "fixture.png"),
            url,
        ]

    monkeypatch.setattr(BrowserSession, "native_command", headless_command)
    return opened


@pytest.mark.browser
@pytest.mark.parametrize("site", [Facebook(), Reddit()])
@pytest.mark.parametrize("accepted", [True, False])
def test_default_login_command_native_handoff(
    tmp_path: Path,
    site_server: str,
    site: FormLoginSite,
    accepted: bool,
    native_headless: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default command verifies both sites after native exit and persists the result."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    (setup.paths.config_dir / "profiles" / "default.toml").write_text(
        'name = "default"\nplans = ["nonexistent"]\npacing = "human"\n'
    )
    site.home_url = f"{site_server}/{site.name}"
    site.login_url = f"{site.home_url}/{'accept' if accepted else 'login'}"
    registry = Registry[Site]("site")
    registry.register(site.name, site)
    monkeypatch.setattr(Sites, "builtins", lambda: registry)
    output = io.StringIO()
    shell = AudreShell(InvocationOptions(machine=True), stdin=TerminalInput(), stdout=output)
    shell.onecmd_plus_hooks(f"login default {site.name}")
    assert shell.command_status == (0 if accepted else 3)
    result = json.loads(output.getvalue())
    assert result["status"] == str(Outcome.SUCCEEDED if accepted else Outcome.AWAITING_LOGIN)
    if not accepted:
        assert "Browser data was retained" in result["data"]["message"]
    assert set(native_headless) == {site.login_url}
    assert (tmp_path / "fixture.png").is_file()
    directory = LoginService.storage_directory(setup.paths.state_dir, "default", site.name)
    assert directory.stat().st_mode & 0o777 == 0o700
    with FileLease(directory / ".audre-owner.lock"):
        assert (directory / "prefs.js").is_file()
    database = Database(setup.paths.database_url(setup.settings))
    try:
        with database.read() as session:
            events = list(session.scalars(select(EventRow).order_by(EventRow.id)))
            assert [
                event.operation for event in events if event.operation.startswith("login.")
            ] == (
                ["login.started", "login.recovered", "login.verified"]
                if accepted
                else ["login.started", "login.unverified"]
            )
            assert events[-1].severity == ("info" if accepted else "warning")
            assert all(event.profile == "default" and event.site == site.name for event in events)
            assert any(
                event.operation == "browser.pacing" and event.severity == "debug"
                for event in events
            )
    finally:
        database.close()
    if accepted:
        with BrowserWorker() as worker:
            with worker.session(directory, PacingPolicy("fast")) as browser:
                assert site.authenticated(browser)


@pytest.mark.browser
def test_interactive_assistance_uses_native_login_and_resumes(
    tmp_path: Path, site_server: str, native_headless: list[str]
) -> None:
    """Pause a live worker, retain storage ownership, and resume headlessly after native login."""
    site = Reddit()
    site.home_url = f"{site_server}/reddit"
    site.login_url = f"{site.home_url}/accept"
    events: list[str] = []
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "assisted", PacingPolicy("fast")) as browser:
            assert (
                LoginAssistance().ensure(site, browser, {}, interactive=True, notify=events.append)
                == Outcome.SUCCEEDED
            )
            assert browser.headless
            assert site.authenticated(browser)
            with pytest.raises(OwnershipUnavailable):
                with FileLease(browser.directory / ".audre-owner.lock"):
                    pytest.fail("Resumed session must still own its storage")
    assert set(native_headless) == {site.login_url}
    assert events == ["authentication_required", "authentication_recovered"]


@pytest.mark.parametrize("cancelled", [True, False])
def test_native_failure_releases_storage_and_never_verifies(
    monkeypatch: pytest.MonkeyPatch, cancelled: bool
) -> None:
    """Interruptions and failed native exits must release ownership without a success event."""
    Initializer().initialize()
    setup = PathResolver().resolve()

    def failed_start(browser: BrowserSession, url: str) -> subprocess.Popen[bytes]:
        del browser, url
        if cancelled:
            raise KeyboardInterrupt
        return subprocess.Popen([sys.executable, "-c", "raise SystemExit(3)"])

    monkeypatch.setattr(BrowserSession, "start_native", failed_start)
    database = Database(setup.paths.database_url(setup.settings))
    try:
        service = LoginService(setup, EventWriter(database, SecretRedactor()))
        with pytest.raises(AudreError, match="cancelled" if cancelled else "status 3"):
            service.run("default", "reddit", interactive=True)
        directory = LoginService.storage_directory(setup.paths.state_dir, "default", "reddit")
        with FileLease(directory / ".audre-owner.lock"):
            assert not (directory / "prefs.js").exists()
        with database.read() as session:
            assert [
                event.operation for event in session.scalars(select(EventRow).order_by(EventRow.id))
            ] == (["login.started", "login.cancelled"] if cancelled else ["login.started"])
    finally:
        database.close()


@pytest.mark.browser
@pytest.mark.parametrize("site", [Facebook(), Reddit()])
def test_automatic_site_credentials_and_restart(
    tmp_path: Path, site_server: str, site: FormLoginSite
) -> None:
    """Keep the configured automatic credential attempt and conservative markers covered."""
    site.home_url = f"{site_server}/{site.name}"
    site.login_url = f"{site.home_url}/login"
    with BrowserWorker() as worker:
        with worker.session(tmp_path / site.name, PacingPolicy("fast")) as browser:
            browser.navigate(site.login_url)
            assert not site.authenticated(browser)
            assert site.login(browser, {"username": "fixture", "password": "fixture!^*"})
            browser.relaunch(headless=True)
            assert site.authenticated(browser)
