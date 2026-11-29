"""Verify opt-in page evidence masks private inputs and traces retain no action arguments."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from time import monotonic

import pytest

from audre.browser.evidence import BrowserActionTrace, BrowserEvidence
from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.errors import AudreError


def test_action_trace_is_bounded_and_reports_omitted_history() -> None:
    """Long runs retain bounded tail evidence with an explicit truncation count."""
    trace = BrowserActionTrace(limit=2)
    for _ in range(3):
        trace.record("navigate", monotonic(), None)
    assert trace.document()["dropped"] == 1
    assert len(trace.entries) == 2


@pytest.mark.browser
def test_real_capture_masks_inputs_and_secrets_and_refuses_login(tmp_path: Path) -> None:
    """Inspect actual PNG pixels and sanitized text without reading cookies or network bodies."""
    evidence = BrowserEvidence(SecretRedactor(["fixture-private-value"]))
    with BrowserWorker() as worker:
        browser = worker.session(tmp_path / "browser", PacingPolicy("fast"))
        with browser:
            page = browser._owned_page()
            page.context.route(
                "**/*",
                lambda route: route.fulfill(
                    content_type="text/html",
                    body="""<div id="account">Account</div>
<p>Useful source content</p>
<input id="private" value="unknown-input-value" style="position:absolute;left:10px;top:100px;width:200px;height:40px">
<p id="secret" style="position:absolute;left:10px;top:200px;width:200px;height:40px;margin:0">fixture-private-value</p>
<div hidden>Bearer hidden-access-token</div>
<script>const secret = "script-private-value";</script>""",
                ),
            )
            browser.trace = BrowserActionTrace()
            browser.navigate("https://fixture.example/content?token=query-private-value")
            browser.fill("#private", "entered-private-value")
            evidence.require_safe_page(page, "https://fixture.example/login", "#account")
            snapshot = evidence.snapshot(page)
            assert "Useful source content" in snapshot and "[REDACTED]" in snapshot
            assert all(
                value not in snapshot
                for value in (
                    "fixture-private-value",
                    "unknown-input-value",
                    "entered-private-value",
                    "hidden-access-token",
                    "script-private-value",
                )
            )
            image = evidence.screenshot(page)
            pixels = page.evaluate(
                """async encoded => {
                    const image = new Image();
                    image.src = 'data:image/png;base64,' + encoded;
                    await image.decode();
                    const canvas = document.createElement('canvas');
                    canvas.width = image.width; canvas.height = image.height;
                    const context = canvas.getContext('2d'); context.drawImage(image, 0, 0);
                    return [110, 210].map(y => Array.from(context.getImageData(20, y, 1, 1).data));
                }""",
                base64.b64encode(image).decode(),
            )
            assert pixels == [[255, 0, 255, 255], [255, 0, 255, 255]]
            trace = json.dumps(browser.trace.document())
            assert "navigate" in trace and "fill" in trace
            assert "private-value" not in trace and "fixture.example" not in trace
            page.set_content('<div id="account">Account</div><input type="password">')
            with pytest.raises(AudreError, match="not eligible"):
                evidence.require_safe_page(page, "https://fixture.example/login", "#account")
            browser.navigate("https://fixture.example/login")
            with pytest.raises(AudreError, match="not eligible"):
                evidence.require_safe_page(page, "https://fixture.example/login", "#account")
            browser.navigate("https://fixture.example/challenge")
            with pytest.raises(AudreError, match="not eligible"):
                evidence.require_safe_page(
                    page, "https://fixture.example/login", "#account", ("/challenge",)
                )
