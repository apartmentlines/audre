"""Verify passive browser failure capture, redaction, lifetime bounds and diagnostic export."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Self, cast
from urllib.parse import urlsplit
import zipfile

import pytest
from playwright.sync_api import (
    Error,
    Page,
    Request,
    Response,
    Route,
    TimeoutError as BrowserTimeout,
)
from pydantic import TypeAdapter
from sqlalchemy import select

from audre.browser.failures import BrowserFailureCapture
from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.config.paths import PathResolver
from audre.diagnostics.context import EventContext
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.logging import EventLogging
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.service import DiagnosticService
from audre.domain.contracts import Event, JsonObject, Outcome
from audre.storage.database import Database
from audre.storage.tables import EventRow


@dataclass(eq=False)
class RequestFixture:
    """Expose only the request metadata the observer is allowed to read."""

    url: str
    resource_type: str = "fetch"
    failure: str | None = None


@dataclass
class ResponseFixture:
    """Supply headers-only status metadata without any response content accessor."""

    request: Request
    status: int


def test_request_lifetimes_statuses_and_bounded_history() -> None:
    """HTTP errors and transport failures survive completion; pending work has ages and limits."""
    now = [10.0]
    capture = BrowserFailureCapture(SecretRedactor(), "fixture", limit=2, clock=lambda: now[0])
    capture.begin("https://fixture.example/post?tracking=private")
    first_request = RequestFixture("https://fixture.example/app.js", "script")
    first = cast(Request, cast(object, first_request))
    second = cast(Request, cast(object, RequestFixture("https://fixture.example/api?key=private")))
    overflow = cast(Request, cast(object, RequestFixture("https://fixture.example/overflow")))
    capture.request(first)
    capture.request(second)
    capture.request(overflow)
    capture.response(cast(Response, cast(object, ResponseFixture(first, 200))))
    now[0] = 15.0
    pending = capture.document("wait_visible", "TimeoutError")["pending_requests"]
    assert isinstance(pending, list)
    assert pending[0] == {
        "id": 1,
        "endpoint": "https://fixture.example/app.js",
        "resource_type": "script",
        "age_seconds": 5.0,
        "status": 200,
        "phase": "receiving_response",
    }
    assert isinstance(pending[1], dict) and pending[1]["phase"] == "awaiting_response"
    assert capture.dropped_requests == 1
    capture.response(cast(Response, cast(object, ResponseFixture(second, 503))))
    capture.finished(second)
    capture.finished(overflow)
    assert list(capture.pending) == [first]
    first_request.failure = "NS_ERROR_NET_RESET"
    capture.failed_request(first)
    assert not capture.pending
    assert [e["kind"] for e in capture.errors] == ["http_error", "request_failed"]
    capture.committed = True
    capture.javascript_error(Error("script crashed"))
    assert capture.dropped_errors == 1 and len(capture.errors) == 2
    capture.begin("https://fixture.example/next")
    assert not capture.pending and not capture.errors and capture.dropped_requests == 0
    with pytest.raises(ValueError, match="positive"):
        BrowserFailureCapture(SecretRedactor(), "fixture", limit=0)


def test_error_text_and_locations_exclude_secrets_and_url_parameters() -> None:
    """Redact before truncation, including encoded path secrets and URLs embedded in messages."""
    capture = BrowserFailureCapture(SecretRedactor(["known-private"]), "fixture")
    capture.committed = True
    assert (
        capture.safe_url(
            "https://user:password@fixture.example/%6b%6eown-private/app.js?opaque=unknown-private#secret"
        )
        == "https://fixture.example/[REDACTED]/app.js"
    )
    capture.javascript_error(
        Error(
            'known-private password="unlisted-private" failed at '
            + "https://user:password@fixture.example/app.js?opaque=unknown-private#fragment"
        )
    )
    text = json.dumps(capture.document("read", "TimeoutError"))
    for secret in (
        "known-private",
        "unlisted-private",
        "unknown-private",
        "user:password",
        "fragment",
    ):
        assert secret not in text
    assert "app.js" in text and "[REDACTED]" in text
    assert capture.safe_url("data:text/plain,private") == "[non-HTTP URL]"
    assert capture.safe_url("https://[invalid") == "[invalid URL]"
    assert capture.text("x" * 20_000) == "[message exceeds capture limit]"
    assert capture.text("known-private", limit=5) == "[REDA"


class BrokenSink:
    """Simulate unavailable diagnostic storage without changing the collection exception."""

    def emit(self, event: Event) -> None:
        del event
        raise RuntimeError("Diagnostic store unavailable")


def test_diagnostic_storage_failure_does_not_escape() -> None:
    """A failure snapshot cannot replace the error that triggered it."""
    capture = BrowserFailureCapture(SecretRedactor(), "fixture")
    capture.page = cast(Page, object())
    with EventLogging.bind(BrokenSink()):
        capture.failure("wait_visible", "TimeoutError")
    assert capture.capture_errors == 1


class FailurePageFixture:
    """Serve early script errors, failed requests and indefinitely pending resources locally."""

    def __init__(self) -> None:
        self.pending: list[Route] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.release()

    def release(self) -> None:
        """Finish controlled pending routes before the browser closes their pages."""
        for route in self.pending:
            route.abort()
        self.pending.clear()

    def route(self, route: Route) -> None:
        """Keep all requests inside controlled routes, including captures started before page readiness."""
        path = urlsplit(route.request.url).path
        if path in {"/pending", "/pending.js"}:
            self.pending.append(route)
            return
        if path == "/broken":
            route.abort("failed")
        elif path == "/http-error":
            route.fulfill(status=503, body="response-body-private")
        elif path == "/healthy":
            route.fulfill(content_type="text/html", body='<main id="ready">Ready</main>')
        else:
            route.fulfill(
                content_type="text/html",
                body="""<!doctype html><body><main hidden></main>
<script>
console.error('known-private bootstrap https://fixture.example/app.js?opaque=query-private');
setTimeout(() => {throw new Error('known-private script failure')}, 0);
fetch('/broken?opaque=query-private', {method:'POST',body:'request-body-private',
    headers:{Authorization:'Bearer header-private'}}).catch(()=>{document.body.dataset.failed='1'});
fetch('/http-error?opaque=query-private').then(r=>r.text()).then(()=>{document.body.dataset.http='1'});
fetch('/pending?opaque=query-private');
</script><script async src="/pending.js?opaque=query-private"></script></body>""",
            )


@pytest.mark.browser
def test_failure_snapshot_survives_reopen_children_relaunch_and_export(
    tmp_path: Path,
    database: Database,
) -> None:
    """Persist early browser evidence while the page exists, with isolated child and navigation histories."""
    redactor = SecretRedactor(["known-private"])
    writer = EventWriter(database, redactor)
    audit = AuditLifecycle(writer)
    run = audit.start_run("default", "fixture", 1, "fixture", "owner", datetime.now(UTC))
    attempt = audit.start_attempt(run, "collect", ["sample"], datetime.now(UTC))
    context = EventContext(run_id=run.id, attempt_id=attempt.id, profile="default", plan="collect")
    fixture = FailurePageFixture()
    capture = BrowserFailureCapture(redactor, "fixture")
    with EventLogging.bind(writer.bind(context)), BrowserWorker() as worker:
        browser = worker.session(tmp_path / "failure-browser", PacingPolicy("fast"))
        browser.failure_capture = capture
        with browser, fixture:
            browser.owned_page().context.route("**/*", fixture.route)
            browser.navigate("https://fixture.example/failure?opaque=query-private")
            browser.wait_until(
                "() => document.body.dataset.failed === '1' && document.body.dataset.http === '1'"
            )
            with pytest.raises(BrowserTimeout):
                browser.wait_visible("#ready", timeout_ms=100)
            with database.read() as session:
                row = session.scalar(
                    select(EventRow).where(EventRow.operation == "browser.failure")
                )
                assert row is not None and row.run_id == str(run.id.value)
                assert row.attempt_id == str(attempt.id.value) and row.site == "fixture"
                evidence = row.details
            errors = TypeAdapter(list[JsonObject]).validate_python(evidence["errors"])
            assert {str(e["kind"]) for e in errors} >= {
                "javascript_error",
                "console_error",
                "http_error",
                "request_failed",
            }
            pending = TypeAdapter(list[JsonObject]).validate_python(evidence["pending_requests"])
            assert {str(r["endpoint"]) for r in pending} >= {
                "https://fixture.example/pending",
                "https://fixture.example/pending.js",
            }
            assert all(
                isinstance(age := r["age_seconds"], (int, float)) and age >= 0 for r in pending
            )
            assert evidence["dom_content_loaded"] is True and evidence["load_event"] is False
            assert evidence["capture_errors"] == 0
            health = evidence["page_health"]
            assert isinstance(health, dict)
            assert health["available"] is True and health["performance_available"] is True
            fixture.release()
            browser.navigate("https://fixture.example/healthy")
            browser.wait_visible("#ready")
            assert not capture.errors and not capture.pending
            with EventLogging.bind(BrokenSink()), pytest.raises(BrowserTimeout):
                browser.wait_visible("#missing", timeout_ms=100)
            assert capture.capture_errors == 1
            with (
                pytest.raises(ValueError, match="Controlled parser"),
                browser.new_page() as child,
                fixture,
            ):
                child.navigate("https://fixture.example/failure")
                child.wait_until(
                    "() => document.body.dataset.failed === '1' && document.body.dataset.http === '1'"
                )
                with pytest.raises(BrowserTimeout):
                    child.wait_visible("#ready", timeout_ms=100)
                assert child.failure_capture is not None and child.failure_capture.errors
                assert not capture.errors and not capture.pending
                raise ValueError("Controlled parser failed with private-source-value")
            assert child.failure_capture is not None
            assert child.failure_capture.page is None and not child.failure_capture.listeners
            browser.relaunch(headless=True)
            browser.owned_page().context.route("**/*", fixture.route)
            browser.navigate("https://fixture.example/healthy")
            browser.wait_visible("#ready")
            assert not capture.errors and len(capture.listeners) == 9
        assert capture.page is None and not capture.listeners and not capture.pending
    audit.transition(
        Event(
            occurred_at=datetime.now(UTC),
            run_id=run.id,
            outcome=Outcome.FAILED,
            severity="error",
            operation="run.completed",
            message="Controlled failure",
        )
    )
    bundle_path = DiagnosticService(PathResolver().resolve(), writer).export(run.id.value)
    with zipfile.ZipFile(bundle_path) as bundle:
        events = bundle.read("events.jsonl").decode()
    assert events.count('"operation": "browser.failure"') == 3
    assert "javascript_error" in events and "pending_requests" in events
    for secret in (
        "known-private",
        "query-private",
        "request-body-private",
        "response-body-private",
        "header-private",
        "private-source-value",
    ):
        assert secret not in events
