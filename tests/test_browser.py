"""Exercise real Camoufox against a controlled local login page without live accounts."""

from __future__ import annotations

from typing import override

import json
import platform
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from random import Random
from threading import Event, Thread

import pytest
from playwright.sync_api import TimeoutError as BrowserTimeout

from audre.browser.login import LoginAssistance
from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserSession, BrowserWorker
from audre.diagnostics.logging import EventLogging
from audre.domain.contracts import Event as DiagnosticEvent
from audre.domain.contracts import Outcome
from audre.domain.errors import AudreError, AuthenticationRequired, ErrorCategory
from audre.domain.interfaces import BrowserOperations
from audre.storage.locks import FileLease, OwnershipUnavailable
from audre.sites.reddit import Reddit


class LoginPage(BaseHTTPRequestHandler):
    """Serve deterministic form, cookie, scroll and delayed-readiness behavior."""

    def do_GET(self) -> None:
        """Issue a persistent cookie only after the controlled login action."""
        if self.path == "/empty-response":
            self.close_connection: bool = True
            return
        empty_errors = {
            "/empty-rate-limit": (429, "7"),
            "/empty-rate-limit-no-delay": (429, None),
            "/empty-forbidden": (403, None),
            "/empty-unavailable": (503, "9"),
        }
        if self.path in empty_errors:
            status, delay = empty_errors[self.path]
            self.send_response(status)
            self.send_header("Content-Length", "0")
            if delay is not None:
                self.send_header("Retry-After", delay)
            self.end_headers()
            return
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
        if self.path == "/embedded-errors":
            marker += '<iframe src="/empty-rate-limit"></iframe>' + '<img src="/empty-forbidden">'
        page = (
            '<html><body style="height:4000px">'
            + f'{marker}<input id="username"><input id="password" type="password">'
            + '<button id="login" onclick="location.href=\'/accept\'">Sign in</button>'
            + '<button id="delayed" style="display:none">Ready</button>'
            + '<button id="load" onclick="Promise.all([fetch(\'/data\').then(r=>r.text()),'
            + "fetch('/data-extra').then(r=>r.text())]).then(()=>document.body.dataset.loaded="
            + '(Number(document.body.dataset.loaded || 0)+1).toString())">Load</button>'
            + '<script>setTimeout(()=>document.querySelector("#delayed").style.display="block",500)</script>'
            + "</body></html>"
        )
        self.wfile.write(page.encode())

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Keep test server request contents out of diagnostics."""


class LocalSite:
    """Use positive authentication checks against the controlled server."""

    name: str = "local"

    def __init__(self, url: str) -> None:
        self.url: str = url
        self.login_url: str = url
        self.attempts: int = 0

    def authenticated(self, browser: BrowserOperations) -> bool:
        """Navigate after every restart before checking the saved cookie."""
        browser.navigate(self.url)
        return browser.visible("#authenticated")

    def login(self, browser: BrowserOperations, credentials: Mapping[str, str]) -> bool:
        """Model unsupported credentials without repeatedly submitting them."""
        del browser, credentials
        self.attempts += 1
        return False


@pytest.mark.browser
def test_restart_requires_detached_captures_and_restores_authenticated_source_reads(
    tmp_path: Path,
    local_page: str,
) -> None:
    """Keep profile ownership and login while discarding old page listeners and buffers."""
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "restart-capture", PacingPolicy("fast")) as browser:
            browser.navigate(local_page + "/accept")
            old_page = browser.owned_page()
            lease = browser.storage_lease.stream
            with browser.capture_responses(local_page + "/data") as old_capture:
                browser.click("#load")
                browser.wait_until("document.body.dataset.loaded === '1'")
                with pytest.raises(AudreError, match="released response captures"):
                    browser.restart()
            with browser.new_page() as child:
                with child.capture_responses(local_page + "/data"):
                    with pytest.raises(AudreError, match="released response captures"):
                        browser.restart()
                generation = child.page_generation
                child.restart()
                assert child.page_generation == generation + 1
                child.navigate(local_page)
                assert child.visible("#authenticated")
            browser.restart()
            assert old_page.is_closed() and browser.owned_page().context is not old_page.context
            assert browser.storage_lease.stream is lease and browser.headless
            assert old_capture.drain() == []
            with browser.capture_responses(local_page + "/data") as current:
                browser.navigate(local_page)
                assert browser.visible("#authenticated")
                browser.click("#load")
                browser.wait_until("document.body.dataset.loaded === '1'")
                assert len(current.drain()) == 1
                assert old_capture.drain() == []
            assert not browser.response_captures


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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep reasoned variable human delays, required fast waits and immediate interruption."""
    durations: list[float] = []
    events: list[DiagnosticEvent] = []

    def record(seconds: float) -> bool:
        durations.append(seconds)
        return False

    monkeypatch.setattr(EventLogging, "event", events.append)
    human = PacingPolicy(random_source=Random(0), waiter=record)
    for _ in range(50):
        human.action("read")
    human.review()
    assert len(durations) == 52
    assert len(set(durations[:50])) == 50
    assert all(0.6 <= delay <= 1.8 for delay in durations[:50])
    assert 10 <= durations[50] <= 30 and 2 <= durations[51] <= 5
    assert [event.details["reason"] for event in events if event.operation == "browser.wait"][
        -2:
    ] == [
        "sustained-work break",
        "page review",
    ]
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
def test_owned_pages_share_authentication_and_preserve_independent_views(
    tmp_path: Path, local_page: str
) -> None:
    """Secondary pages preserve feed state, capture only their responses, and cannot outlive ownership."""
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "pages", PacingPolicy("fast")) as browser:
            browser.navigate(local_page + "/accept")
            browser.fill("#username", "retained feed")
            with browser.new_page() as discussion:
                discussion.navigate(local_page)
                assert discussion.visible("#authenticated")
                original = discussion.owned_page()
                discussion.renew_page()
                replacement = discussion.owned_page()
                assert original.is_closed()
                discussion.navigate(local_page)
                assert discussion.visible("#authenticated")
                discussion.fill("#username", "discussion")
                browser.scroll(600)
                browser.wait_until("scrollY > 0")
                assert discussion.evaluate("scrollY") == 0
                assert (
                    browser.evaluate("document.querySelector('#username').value") == "retained feed"
                )
                with browser.capture_responses(local_page + "/data") as feed_responses:
                    with discussion.capture_responses(local_page + "/data") as discussion_responses:
                        discussion.click("#load")
                        discussion.wait_until("document.body.dataset.loaded === '1'")
                        assert len(discussion_responses.drain()) == 1
                        assert feed_responses.drain() == []
                        browser.click("#load")
                        browser.wait_until("document.body.dataset.loaded === '1'")
                        assert len(feed_responses.drain()) == 1
                        assert discussion_responses.drain() == []
                with ThreadPoolExecutor(max_workers=1) as executor:
                    with pytest.raises(AudreError, match="worker thread"):
                        executor.submit(discussion.evaluate, "1").result()
            assert replacement.is_closed()
            assert browser.owned_page().context.pages == [browser.owned_page()]
            with pytest.raises(AudreError, match="closed"):
                discussion.evaluate("1")
            assert browser.visible("#authenticated")
            assert browser.evaluate("document.querySelector('#username').value") == "retained feed"


@pytest.mark.browser
def test_bounded_extraction_and_positive_legacy_reddit_authentication(
    tmp_path: Path, local_page: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Extraction timeouts return control, while legacy authentication requires both source markers."""
    site = Reddit()
    site.home_url = local_page
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "bounded", PacingPolicy("fast")) as browser:
            browser.navigate(local_page)
            assert browser.evaluate("() => false") is False
            with pytest.raises(AudreError, match="Browser transport interrupted") as failure:
                browser.navigate(local_page.rstrip("/") + "/empty-response")
            assert failure.value.category == ErrorCategory.TRANSIENT
            assert local_page not in str(failure.value)
            browser.navigate(local_page)
            assert browser.evaluate("null") is None
            assert browser.evaluate("async () => ({items: [1, 2]})") == {"items": [1, 2]}
            with pytest.raises(BrowserTimeout):
                browser.evaluate("() => new Promise(() => {})", timeout_ms=100)
            assert browser.evaluate("() => 'responsive'") == "responsive"
            browser.owned_page().set_content(
                '<body class="loggedin"><main>Comment listing</main><form method="post" action="/logout" hidden></form></body>'
            )
            assert site.authenticated(browser)
            browser.owned_page().set_content(
                '<body><main>Comment listing</main><form method="post" action="/logout" hidden></form></body>'
            )
            assert not site.authenticated(browser)
            with pytest.raises(BrowserTimeout):
                site.require_authenticated(browser, timeout_ms=1000)

            def unresponsive(expression: str, timeout_ms: float = 15_000) -> None:
                del expression, timeout_ms
                raise BrowserTimeout("Controlled document readiness timeout")

            with monkeypatch.context() as patch:
                patch.setattr(browser, "wait_visible", unresponsive)
                with pytest.raises(BrowserTimeout):
                    site.require_authenticated(browser, timeout_ms=1000)
            browser.owned_page().set_content('<input name="password" type="password">')
            with pytest.raises(AuthenticationRequired):
                site.require_authenticated(browser, timeout_ms=1000)
            browser.owned_page().set_content(
                '<body><main>Source loading</main><script>setTimeout(()=>{document.body.classList.add("loggedin");document.body.insertAdjacentHTML("beforeend", \'<form action="/logout" method="post" hidden></form>\')},4000)</script></body>'
            )
            site.require_authenticated(browser, timeout_ms=5000)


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
def test_empty_navigation_errors_preserve_http_status_and_retry_timing(
    tmp_path: Path, local_page: str
) -> None:
    """Empty error pages retain server status and timing across failed and successful navigations."""
    cases = (
        ("empty-rate-limit", 429, ErrorCategory.RATE_LIMIT, 7),
        ("empty-rate-limit-no-delay", 429, ErrorCategory.RATE_LIMIT, None),
        ("empty-forbidden", 403, ErrorCategory.HARD, None),
        ("empty-unavailable", 503, ErrorCategory.TRANSIENT, 9),
    )
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "http-errors", PacingPolicy("fast")) as browser:
            for path, status, category, delay in cases:
                with pytest.raises(AudreError, match=f"HTTP {status}") as failure:
                    browser.navigate(f"{local_page}/{path}")
                assert failure.value.category == category
                assert failure.value.retry_after == delay
                browser.wait_until(
                    "document.documentURI.startsWith('about:neterror') && "
                    + "new URL(document.documentURI).searchParams.get('u') === "
                    + f"{json.dumps(f'{local_page}/{path}')}"
                )
                browser.owned_page().wait_for_load_state("domcontentloaded")
                browser.navigate(local_page)
                assert browser.visible("#login")


@pytest.mark.browser
def test_child_http_failures_do_not_override_main_document_navigation(
    tmp_path: Path, local_page: str
) -> None:
    """A readable main document remains usable when its iframe or image fails."""
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "embedded-http-errors", PacingPolicy("fast")) as browser:
            page = browser.owned_page()
            with (
                page.expect_response(f"{local_page}/empty-rate-limit") as child,
                page.expect_response(f"{local_page}/empty-forbidden") as image,
            ):
                browser.navigate(f"{local_page}/embedded-errors")
            assert child.value.status == 429 and child.value.frame != page.main_frame
            assert image.value.status == 403 and image.value.request.resource_type == "image"
            assert browser.visible("#login")
            browser.navigate(local_page)
            assert browser.visible("#login")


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
                assert navigation.value.category == ErrorCategory.RATE_LIMIT
                assert navigation.value.retry_after == 7
                with pytest.raises(AudreError, match="HTTP 429") as failure:
                    responses.drain()
                assert failure.value.category == ErrorCategory.RATE_LIMIT
                assert failure.value.retry_after == 7
