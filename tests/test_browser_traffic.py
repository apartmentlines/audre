"""Exercise headless cooldown, background silence and read resumption on loopback only."""

from __future__ import annotations

from typing import override

from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock

import pytest
from playwright.sync_api import BrowserContext, Error as BrowserError, Page, Response

from audre.browser.pacing import PacingPolicy
from audre.browser.login import LoginAssistance
from audre.browser.rate_limits import SiteCooldown
from audre.browser.session import BrowserWorker
from audre.browser.traffic import BrowserTraffic
from audre.config.rate_limits import RateLimitPolicy
from audre.domain.contracts import JsonObject, Outcome
from audre.domain.errors import AudreError, ErrorCategory
from audre.domain.retrieval import CollectionScope
from audre.sites.traversal import CollectionAttempt
from audre.sites.reddit import Reddit
from .test_rate_limits import FakeTime


class TrafficServer(ThreadingHTTPServer):
    """Retain only local fixture request counts and selectable failure behavior."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), TrafficPage)
        self.paths: list[str] = []
        self.remaining: int = 2


class TrafficPage(BaseHTTPRequestHandler):
    """Expose controlled empty 429s, fetch failures and background polling."""

    def do_GET(self) -> None:
        server = self.server
        assert isinstance(server, TrafficServer)
        server.paths.append(self.path)
        if self.path in {"/limited", "/data"} and server.remaining:
            server.remaining -= 1
            self.send_response(429)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        if self.path == "/quota" and server.remaining:
            server.remaining -= 1
            self.send_header("Retry-After", "7")
            self.send_header("X-Ratelimit-Remaining", "0")
            self.send_header("X-Ratelimit-Reset", "5")
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if self.path == "/poll":
            body = "<script>setInterval(()=>fetch('/ping').catch(()=>{}),30)</script>Polling"
        elif self.path == "/read":
            body = """<button id="load" onclick="fetch('/data').then(r=>{
                if(r.ok) document.body.dataset.complete='yes';
            }).catch(()=>{})">Load</button>"""
        elif self.path == "/auth":
            body = (
                '<shreddit-app user-logged-in="true">Account</shreddit-app>'
                if "auth=yes" in self.headers.get("Cookie", "")
                else '<form method="post" action="/login"><input name="username">'
                + '<input name="password" type="password"><button type="submit">Sign in</button></form>'
            )
        else:
            body = '<p id="ready">Complete</p>'
        try:
            self.wfile.write(body.encode())
        except BrokenPipeError, ConnectionResetError:
            pass

    def do_POST(self) -> None:
        """Accept a fixture login once, returning throttling before the next session check."""
        server = self.server
        assert isinstance(server, TrafficServer)
        server.paths.append("POST " + self.path)
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.send_response(429)
        self.send_header("Set-Cookie", "auth=yes; Path=/; SameSite=Lax")
        self.send_header("Content-Length", "0")
        self.end_headers()

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Suppress raw fixture request output."""


@pytest.fixture
def traffic_server() -> Iterator[TrafficServer]:
    server = TrafficServer()
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("aborted", [False, True])
def test_cooldown_settles_pending_document_before_reopening_traffic(
    tmp_path: Path, aborted: bool
) -> None:
    """An already-loaded old document cannot stand in for the interrupted form commit."""
    clock = FakeTime()
    circuit = SiteCooldown(
        tmp_path,
        "reddit",
        RateLimitPolicy(initial_cooldown_seconds=2, jitter_fraction=0),
        Event(),
        clock=clock.clock,
        waiter=clock.wait,
    )
    traffic = BrowserTraffic(circuit, "127.0.0.1")
    page, context, response = Mock(spec=Page), Mock(spec=BrowserContext), Mock(spec=Response)
    response.url = "http://127.0.0.1/login"
    response.status, response.headers = 429, {}
    response.request.is_navigation_request.return_value = True
    response.request.resource_type = "document"
    response.frame = page.main_frame
    response.frame.page = page
    committed = False

    def commit(url: str, *, wait_until: str, timeout: int) -> None:
        del timeout
        nonlocal committed
        assert url == response.url and wait_until == "commit"
        if aborted:
            raise BrowserError("Navigation aborted while offline")
        committed = True

    def stop(expression: str) -> None:
        nonlocal committed
        assert expression == "window.stop()"
        committed = True

    def offline(enabled: bool) -> None:
        if not enabled:
            assert committed, "Traffic reopened while the form navigation was still pending"

    page.wait_for_url.side_effect = commit
    page.evaluate.side_effect = stop
    context.set_offline.side_effect = offline
    traffic.context, traffic.active_page = context, page
    traffic.acquire()
    try:
        traffic.response(response)
        traffic.recover()
        assert not traffic.pending
    finally:
        traffic.close()


@pytest.mark.browser
def test_empty_429_resumes_same_navigation_with_no_background_traffic(
    tmp_path: Path, traffic_server: TrafficServer
) -> None:
    clock, cancellation = FakeTime(), Event()
    attempt = CollectionAttempt(datetime.now(UTC), clock=clock.clock)
    deadline = attempt.target(
        CollectionScope(
            entity="fixture", site="reddit", target="https://www.reddit.com/r/fixture/"
        ),
        0.5,
    )
    events: list[tuple[str, JsonObject]] = []

    def observed(name: str, details: JsonObject) -> None:
        events.append((name, details))
        if name == "rate_limit.wait":
            clock.now += 1

    circuit = SiteCooldown(
        tmp_path,
        "reddit",
        RateLimitPolicy(initial_cooldown_seconds=2, jitter_fraction=0),
        cancellation,
        clock=clock.clock,
        waiter=clock.wait,
    )
    origin = f"http://127.0.0.1:{traffic_server.server_port}"
    with BrowserWorker() as worker:
        browser = worker.session(tmp_path / "browser", PacingPolicy("fast"))
        traffic = BrowserTraffic(
            circuit,
            "127.0.0.1",
            pause=lambda: attempt.site_cooldown("reddit"),
            emit=observed,
        )
        browser.traffic = traffic
        with browser:
            with browser.new_page() as background:
                background.navigate(origin + "/poll")
                raw_page = browser.owned_page()
                checked: set[int] = set()

                def wait(seconds: float) -> None:
                    if traffic.pending and circuit.state.level not in checked:
                        raw_page.wait_for_timeout(100)
                        before = len(traffic_server.paths)
                        raw_page.wait_for_timeout(150)
                        assert len(traffic_server.paths) == before
                        checked.add(circuit.state.level)
                    clock.wait(seconds)

                circuit.waiter = wait
                browser.navigate(origin + "/limited")
                assert browser.text("#ready") == "Complete"
                assert traffic_server.paths.count("/limited") == 3
                assert checked == {1, 2}
                assert circuit.state.level == 2
                assert deadline.excluded == 6
                assert deadline.elapsed == 0
                traffic_server.remaining = 1
                browser.navigate(origin + "/quota")
                assert browser.text("#ready") == "Complete"
                assert traffic_server.paths.count("/quota") == 2
                assert deadline.excluded == 43
                assert circuit.state.level == 3
    assert [name for name, _ in events] == ["rate_limit.wait", "rate_limit.resume"] * 3
    assert circuit.lease.stream is None


@pytest.mark.browser
@pytest.mark.parametrize("replacement", ["none", "page", "browser"])
def test_fetch_throttling_replays_read_unit_without_replaying_completed_work(
    tmp_path: Path, traffic_server: TrafficServer, replacement: str
) -> None:
    clock = FakeTime()
    origin = f"http://127.0.0.1:{traffic_server.server_port}"
    circuit = SiteCooldown(
        tmp_path,
        "local",
        RateLimitPolicy(initial_cooldown_seconds=2, jitter_fraction=0),
        Event(),
        clock=clock.clock,
        waiter=clock.wait,
    )
    completed = ["prior discussion"]
    with BrowserWorker() as worker:
        browser = worker.session(tmp_path / "fetch-browser", PacingPolicy("fast"))
        browser.traffic = BrowserTraffic(circuit, "127.0.0.1")
        with browser:
            if replacement != "none":
                original = browser.owned_page()
                traffic = browser.traffic
                if replacement == "page":
                    browser.renew_page()
                else:
                    browser.restart()
                assert original.is_closed()
                assert (browser.owned_page().context is original.context) == (replacement == "page")
                assert browser.traffic is traffic

            def read() -> str:
                browser.navigate(origin + "/read")
                browser.click("#load")
                browser.wait_until("document.body.dataset.complete === 'yes'", timeout_ms=2000)
                return "current discussion"

            with browser.capture_responses(origin + "/data") as responses:
                from audre.sites.recovery import ReadRecovery
                from audre.sites.traversal import TargetDeadline

                deadline = TargetDeadline(60)
                completed.append(
                    ReadRecovery(
                        browser,
                        deadline,
                        lambda: None,
                        lambda event: None,
                        site="local",
                        target=origin,
                        source_id="current",
                    ).run(lambda page: read())
                )
                assert responses.drain() == ['<p id="ready">Complete</p>']
                assert deadline.read_retries == 0
            assert completed == ["prior discussion", "current discussion"]
            assert traffic_server.paths.count("/data") == 3
            assert traffic_server.paths.count("/read") == 3
            assert circuit.state.level == 2


@pytest.mark.browser
def test_cancelled_cooldown_closes_browser_and_retains_restart_deadline(
    tmp_path: Path, traffic_server: TrafficServer
) -> None:
    """Cancel an offline wait promptly without clearing its durable site circuit."""
    clock, cancellation = FakeTime(), Event()
    circuit = SiteCooldown(
        tmp_path,
        "reddit",
        RateLimitPolicy(jitter_fraction=0),
        cancellation,
        clock=clock.clock,
        waiter=lambda seconds: cancellation.set(),
    )
    origin = f"http://127.0.0.1:{traffic_server.server_port}"
    with BrowserWorker() as worker:
        browser = worker.session(
            tmp_path / "cancelled", PacingPolicy("fast", cancellation=cancellation)
        )
        traffic = BrowserTraffic(circuit, "127.0.0.1")
        browser.traffic = traffic
        with pytest.raises(AudreError) as error:
            with browser:
                browser.navigate(origin + "/limited")
        assert error.value.category == ErrorCategory.CANCELLATION
        assert traffic_server.paths.count("/limited") == 1
        assert traffic.context is None and traffic.pause_context is None
        assert circuit.lease.stream is None
    restarted = SiteCooldown(tmp_path, "reddit", RateLimitPolicy(), Event(), clock=clock.clock)
    restarted.acquire()
    try:
        assert restarted.state.blocked_until == clock.now + 900
        assert restarted.state.level == 1
    finally:
        restarted.release()


@pytest.mark.browser
def test_throttled_login_verifies_after_cooldown_without_resubmitting_credentials(
    tmp_path: Path, traffic_server: TrafficServer
) -> None:
    """A rate-limited submission resumes a GET verification, never another credential POST."""
    clock = FakeTime()
    origin = f"http://127.0.0.1:{traffic_server.server_port}"
    site = Reddit()
    site.home_url = site.login_url = origin + "/auth"
    circuit = SiteCooldown(
        tmp_path,
        "reddit",
        RateLimitPolicy(initial_cooldown_seconds=2, jitter_fraction=0),
        Event(),
        clock=clock.clock,
        waiter=clock.wait,
    )
    with BrowserWorker() as worker:
        browser = worker.session(tmp_path / "login", PacingPolicy("fast"))
        browser.traffic = BrowserTraffic(circuit, "127.0.0.1")
        with browser:
            outcome = LoginAssistance().ensure(
                site,
                browser,
                {"username": "fixture", "password": "fixture-secret"},
                interactive=False,
            )
            assert outcome == Outcome.SUCCEEDED
            assert traffic_server.paths.count("POST /login") == 1
            assert traffic_server.paths.count("/auth") == 3
            assert circuit.state.level == 1
