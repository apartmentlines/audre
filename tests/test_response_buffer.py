"""Verify completed response capture and safe transport failure classification."""

from __future__ import annotations

from typing import override

from typing import cast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event as Signal, Thread
from pathlib import Path

import pytest
from playwright.sync_api import Error as BrowserError, Request, Response

from audre.browser.responses import ResponseBuffer
from audre.domain.errors import AudreError, ErrorCategory
from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker


class CapturedRequest:
    """Supply an endpoint with private query data that must never enter diagnostics."""

    url: str = "https://www.facebook.com/api/graphql/?secret=private"
    failure: str | None = None

    def __init__(self, body: bytes | Exception = b"complete") -> None:
        self.value: CapturedResponse = CapturedResponse(self, body)

    def response(self) -> Response:
        """Return the response associated with this request."""
        return cast(Response, cast(object, self.value))


class CapturedResponse:
    """Count body accesses so header callbacks cannot accidentally block on downloads."""

    url: str = CapturedRequest.url
    status: int = 200
    headers: dict[str, str] = {}

    def __init__(self, request: CapturedRequest, body: bytes | Exception) -> None:
        self.request: Request = cast(Request, cast(object, request))
        self.payload: bytes | Exception = body
        self.reads: int = 0

    def body(self) -> bytes:
        """Return downloaded bytes or a controlled driver failure."""
        self.reads += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def test_capture_waits_for_completion_and_preserves_request_order() -> None:
    buffer = ResponseBuffer("https://www.facebook.com/api/graphql/", lambda: None)
    first, second = CapturedRequest(b"first"), CapturedRequest(b"second")
    for request in (first, second):
        buffer.started(cast(Request, cast(object, request)))
        buffer.receive(request.response())
    assert first.value.reads == second.value.reads == 0
    buffer.finished(cast(Request, cast(object, second)))
    assert buffer.drain() == []
    buffer.finished(cast(Request, cast(object, first)))
    assert buffer.drain() == ["first", "second"]


@pytest.mark.parametrize(
    ("failure", "category"),
    [
        (
            BrowserError("NS_ERROR_NET_RESET https://private/?secret=value"),
            ErrorCategory.TRANSIENT,
        ),
        (
            BrowserError(
                "Response.body: Response body for POST https://private/?secret=value was evicted!"
            ),
            ErrorCategory.TRANSIENT,
        ),
        (BrowserError("Response.body: Response body is unavailable"), ErrorCategory.TRANSIENT),
        (BrowserError("Response body is unavailable for redirect responses"), ErrorCategory.HARD),
        (
            BrowserError("Protocol error: unknown internal invariant"),
            ErrorCategory.HARD,
        ),
        (b"\xff", ErrorCategory.HARD),
    ],
)
def test_response_errors_keep_safe_classification(
    failure: bytes | Exception, category: ErrorCategory
) -> None:
    buffer = ResponseBuffer("https://www.facebook.com/api/graphql/", lambda: None)
    request = CapturedRequest(failure)
    buffer.started(cast(Request, cast(object, request)))
    buffer.receive(request.response())
    buffer.finished(cast(Request, cast(object, request)))
    with pytest.raises(AudreError) as raised:
        buffer.drain()
    assert raised.value.category == category
    assert "private" not in str(raised.value)
    assert "secret" not in str(raised.value)


def test_failed_request_is_not_empty_success_and_reset_ignores_old_requests() -> None:
    buffer = ResponseBuffer("https://www.facebook.com/api/graphql/", lambda: None)
    request = CapturedRequest()
    buffer.started(cast(Request, cast(object, request)))
    request.failure = "NS_BINDING_ABORTED"
    buffer.failed(cast(Request, cast(object, request)))
    with pytest.raises(AudreError) as raised:
        buffer.drain()
    assert raised.value.category == ErrorCategory.TRANSIENT
    buffer.reset()
    buffer.finished(cast(Request, cast(object, request)))
    assert request.value.reads == 0
    assert buffer.drain() == []


@pytest.mark.parametrize("boundary", ["response", "body"])
@pytest.mark.parametrize("reset", [False, True])
@pytest.mark.parametrize(
    "payload", [b"discarded source", b"\xff", BrowserError("NS_ERROR_NET_RESET")]
)
def test_interrupted_capture_does_not_retain_late_body(
    monkeypatch: pytest.MonkeyPatch, boundary: str, reset: bool, payload: bytes | Exception
) -> None:
    """A callback resumed after capture cleanup cannot restore discarded source content."""
    buffer = ResponseBuffer("https://www.facebook.com/api/graphql/", lambda: None)
    request = CapturedRequest(payload)
    captured = cast(Request, cast(object, request))
    buffer.started(captured)
    read_body = request.value.body
    interrupt = buffer.reset if reset else buffer.clear

    def interrupted_response() -> Response:
        """Complete a response lookup after the owner interrupts the capture."""
        interrupt()
        return cast(Response, cast(object, request.value))

    def interrupted_body() -> bytes:
        """Complete a body read after the owner interrupts the capture."""
        interrupt()
        return read_body()

    if boundary == "response":
        monkeypatch.setattr(request, "response", interrupted_response)
    else:
        monkeypatch.setattr(request.value, "body", interrupted_body)
    buffer.finished(captured)
    assert buffer.drain() == []
    fresh = cast(Request, cast(object, CapturedRequest(b"fresh source")))
    buffer.started(fresh)
    buffer.finished(fresh)
    assert buffer.drain() == ["fresh source"]


class StreamingResponse(BaseHTTPRequestHandler):
    """Hold a source body after headers until the browser proves it remains responsive."""

    release: Signal = Signal()

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        if self.path == "/stream":
            self.wfile.flush()
            self.release.wait(10)
            self.wfile.write(b"complete source")
        else:
            self.wfile.write(
                b"""<button id="read" onclick="fetch('/stream').then(r=>r.text())"""
                + b""".then(()=>document.body.dataset.done='yes')">Read</button>"""
            )

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Keep server traffic out of the test output."""


@pytest.mark.browser
def test_headers_do_not_block_page_work_and_body_arrives_only_after_download(
    tmp_path: Path,
) -> None:
    StreamingResponse.release.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), StreamingResponse)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    try:
        with BrowserWorker() as worker:
            with worker.session(tmp_path / "stream", PacingPolicy("fast")) as browser:
                browser.navigate(origin)
                with browser.capture_responses(origin + "/stream") as buffer:
                    with browser.owned_page().expect_response(origin + "/stream"):
                        browser.click("#read")
                    assert buffer.drain() == []
                    assert browser.evaluate("1 + 1") == 2
                    StreamingResponse.release.set()
                    browser.wait_until("document.body.dataset.done === 'yes'")
                    assert buffer.drain() == ["complete source"]
    finally:
        StreamingResponse.release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
