"""Exercise real Camoufox against a controlled local login page without live accounts."""

from __future__ import annotations

import logging
import platform
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from random import Random
from threading import Event, Thread

import pytest

from audre.browser.login import LoginAssistance
from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserSession, BrowserWorker
from audre.domain.contracts import Outcome
from audre.domain.errors import AudreError, ErrorCategory
from audre.domain.interfaces import BrowserOperations
from audre.storage.locks import FileLease, OwnershipUnavailable


class LoginPage(BaseHTTPRequestHandler):
    """Serve deterministic form, cookie, scroll and delayed-readiness behavior."""

    def do_GET(self) -> None:
        """Issue a persistent cookie only after the controlled login action."""
        if self.path == "/retry":
            self.send_response(429)
            self.send_header("Retry-After", "7")
            self.end_headers()
            self.wfile.write(b"Temporarily limited")
            return
        if self.path in {"/data", "/data-extra"}:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"items":["fixture"]}')
            return
        authenticated = "audre_test=yes" in self.headers.get("Cookie", "")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if self.path == "/accept":
            self.send_header("Set-Cookie", "audre_test=yes; Max-Age=3600; Path=/; SameSite=Lax")
            authenticated = True
        self.end_headers()
        marker = '<div id="authenticated">Signed in</div>' if authenticated else ""
        page = (
            '<html><body style="height:4000px">'
            f'{marker}<input id="username"><input id="password" type="password">'
            '<button id="login" onclick="location.href=\'/accept\'">Sign in</button>'
            '<button id="delayed" style="display:none">Ready</button>'
            '<button id="load" onclick="Promise.all([fetch(\'/data\').then(r=>r.text()),'
            "fetch('/data-extra').then(r=>r.text())]).then(()=>document.body.dataset.loaded="
            '(Number(document.body.dataset.loaded || 0)+1).toString())">Load</button>'
            '<script>setTimeout(()=>document.querySelector("#delayed").style.display="block",500)</script>'
            "</body></html>"
        )
        self.wfile.write(page.encode())

    def log_message(self, format: str, *args: object) -> None:
        """Keep test server request contents out of diagnostics."""


class LocalSite:
    """Use positive authentication checks against the controlled server."""

    name = "local"

    def __init__(self, url: str) -> None:
        self.url = url
        self.login_url = url
        self.attempts = 0

    def authenticated(self, browser: BrowserOperations) -> bool:
        """Navigate after every restart before checking the saved cookie."""
        browser.navigate(self.url)
        return browser.visible("#authenticated")

    def login(self, browser: BrowserOperations, credentials: Mapping[str, str]) -> bool:
        """Model unsupported credentials without repeatedly submitting them."""
        self.attempts += 1
        return False


@pytest.fixture
def local_page() -> Iterator[str]:
    """Run a real loopback HTTP server and reliably release its thread/socket."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), LoginPage)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_pacing_variation_fast_required_and_cancellation(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep reasoned variable human delays, required fast waits and immediate interruption."""
    durations: list[float] = []

    def record(seconds: float) -> bool:
        durations.append(seconds)
        return False

    caplog.set_level(logging.DEBUG, logger="audre.browser.pacing")
    monkeypatch.setattr(logging.getLogger("audre.browser.pacing"), "handlers", [caplog.handler])
    human = PacingPolicy(random_source=Random(0), waiter=record)
    for _ in range(50):
        human.action("read")
    human.review()
    assert len(durations) == 52
    assert len(set(durations[:50])) == 50
    assert all(0.6 <= delay <= 1.8 for delay in durations[:50])
    assert 10 <= durations[50] <= 30 and 2 <= durations[51] <= 5
    assert "sustained-work break" in caplog.text and "page review" in caplog.text
    fast = PacingPolicy("fast", waiter=record)
    fast.action("read")
    fast.review()
    assert len(durations) == 52
    fast.wait("retry", 1, 1, required=True)
    assert durations[-1] == 1
    cancellation = Event()
    cancellation.set()
    with pytest.raises(AudreError, match="cancelled"):
        PacingPolicy(cancellation=cancellation).action("read")
    with pytest.raises(AudreError, match="cancelled"):
        PacingPolicy(waiter=lambda _: True).review()


@pytest.mark.browser
def test_real_persistence_ownership_and_readiness(tmp_path: Path, local_page: str) -> None:
    """Retain cookies over restarts, reject alias/thread contention and keep fast readiness."""
    directory = tmp_path / "browser"
    alias = tmp_path / "alias"
    with BrowserWorker() as worker:
        with worker.session(directory, PacingPolicy("fast")) as browser:
            browser.navigate(local_page)
            platform_token = {"Linux": "Linux", "Darwin": "Macintosh", "Windows": "Windows"}[
                platform.system()
            ]
            user_agent = browser.evaluate("navigator.userAgent")
            assert isinstance(user_agent, str) and platform_token in user_agent
            assert not browser.visible("#authenticated")
            browser.wait_visible("#delayed")
            browser.fill("#username", "controlled user")
            assert (
                browser.evaluate("document.querySelector('#username').value") == "controlled user"
            )
            browser.click("#login")
            browser.wait_visible("#authenticated")
            alias.symlink_to(directory, target_is_directory=True)
            with pytest.raises(OwnershipUnavailable, match="already owned"):
                with worker.session(alias, PacingPolicy("fast")):
                    pytest.fail("Aliased browser directory allowed a second owner")
            with ThreadPoolExecutor(max_workers=1) as pool:
                with pytest.raises(AudreError, match="worker thread"):
                    pool.submit(browser.text, "body").result()
            with worker.session(tmp_path / "other-site", PacingPolicy("fast")) as other:
                other.navigate(local_page)
                assert not other.visible("#authenticated")
        with worker.session(directory, PacingPolicy("fast")) as restarted:
            restarted.navigate(local_page)
            assert restarted.visible("#authenticated")
    with FileLease(directory / ".audre-owner.lock"):
        assert True


@pytest.mark.browser
def test_real_human_input_and_headless_login_restart(tmp_path: Path, local_page: str) -> None:
    """Verify real paced inputs and saved authentication using headless contexts only."""
    site = LocalSite(local_page)
    assistance = LoginAssistance()
    delays: list[float] = []

    def record(seconds: float) -> bool:
        delays.append(seconds)
        return False

    def complete_fixture_login(browser: BrowserSession) -> None:
        assert browser.headless is True
        browser.fill("#username", "local", paced=True)
        browser.fill("#password", "private controlled fixture", paced=True)
        browser.click("#login")
        browser.wait_visible("#authenticated")
        browser.scroll(900)

    with BrowserWorker() as worker:
        with worker.session(tmp_path / "browser", PacingPolicy(waiter=record)) as browser:
            for _ in range(2):
                assert (
                    assistance.ensure(site, browser, {"username": "rejected"}, interactive=False)
                    == Outcome.DEFERRED
                )
            assert site.attempts == 1
            assert browser.headless is True
            complete_fixture_login(browser)
            browser.relaunch(headless=True)
            assert assistance.ensure(site, browser, {}, interactive=False) == Outcome.SUCCEEDED
            assert browser.headless is True
            assert site.authenticated(browser)
            assert any(0.04 <= value <= 0.12 for value in delays)
            assert any(0.15 <= value <= 0.4 for value in delays)
        with worker.session(tmp_path / "browser", PacingPolicy("fast")) as saved:
            assert assistance.ensure(site, saved, {}, interactive=False) == Outcome.SUCCEEDED


@pytest.mark.browser
def test_bounded_response_reads_follow_browser_ownership(tmp_path: Path, local_page: str) -> None:
    """Read only the selected response endpoint and surface budget/ownership violations."""
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "responses", PacingPolicy("fast")) as browser:
            browser.navigate(local_page)
            with browser.capture_responses(f"{local_page}/data") as responses:
                browser.click("#load")
                browser.wait_until("document.body.dataset.loaded === '1'")
                assert responses.drain() == ['{"items":["fixture"]}']
                assert responses.drain() == []
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with pytest.raises(AudreError, match="worker thread"):
                        pool.submit(responses.drain).result()
            with browser.capture_responses(f"{local_page}/data", max_bytes=1) as responses:
                browser.click("#load")
                browser.wait_until("document.body.dataset.loaded === '2'")
                with pytest.raises(AudreError, match="budget exceeded"):
                    responses.drain()
            with browser.capture_responses(f"{local_page}/data") as responses:
                browser.click("#load")
                browser.wait_until("document.body.dataset.loaded === '3'")
                assert responses.drain() == ['{"items":["fixture"]}']
            with browser.capture_responses(f"{local_page}/retry") as responses:
                with pytest.raises(AudreError, match="HTTP 429") as navigation:
                    browser.navigate(f"{local_page}/retry")
                assert navigation.value.category == ErrorCategory.TRANSIENT
                assert navigation.value.retry_after == 7
                with pytest.raises(AudreError, match="HTTP 429") as failure:
                    responses.drain()
                assert failure.value.category == ErrorCategory.TRANSIENT
                assert failure.value.retry_after == 7
