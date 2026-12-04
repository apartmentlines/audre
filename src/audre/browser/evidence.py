"""Capture bounded browser diagnostics without request bodies, credentials or login pages."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
import re
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import Page

from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError


class BrowserActionTrace:
    """Retain only operation labels, times and exception types in a bounded action history."""

    def __init__(self, limit: int = 1000) -> None:
        self.entries: deque[JsonObject] = deque(maxlen=limit)
        self.dropped: int = 0

    def record(self, operation: str, started: float, error: str | None) -> None:
        """Accept no URL, selector, expression, entered value or network payload."""
        if len(self.entries) == self.entries.maxlen:
            self.dropped += 1
        self.entries.append(
            {
                "operation": operation,
                "finished_at": datetime.now(UTC).isoformat(),
                "elapsed_seconds": monotonic() - started,
                "error_type": error,
            }
        )

    def document(self) -> JsonObject:
        """Identify format and truncation explicitly for diagnostic consumers."""
        return {
            "format": "audre.browser-actions.v1",
            "dropped": self.dropped,
            "actions": list(self.entries),
        }


class BrowserEvidence:
    """Read an authenticated page without navigating, fetching assets or examining session state."""

    excluded: str = "input, textarea, select, [contenteditable], iframe, canvas, svg, img, video"

    def __init__(self, redactor: SecretRedactor) -> None:
        self.redactor: SecretRedactor = redactor

    def require_safe_page(
        self, page: Page, login_url: str, marker: str, challenge_paths: tuple[str, ...] = ()
    ) -> None:
        """Require the expected origin, an account marker and no credential fields."""
        current, login = urlsplit(page.url), urlsplit(login_url)
        if (
            (current.scheme, current.netloc) != (login.scheme, login.netloc)
            or current.path.rstrip("/") == login.path.rstrip("/")
            or any(path in current.path for path in challenge_paths)
            or page.locator('input[type="password"]').count()
            or not page.locator(marker).first.is_visible()
        ):
            raise AudreError("Browser page is not eligible for diagnostic capture")

    def snapshot(self, page: Page) -> str:
        """Return visible text, excluding form/editable fields and executable/embedded content."""
        text = page.evaluate(r"""() => {
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                const parts = [];
                let size = 0, nodes = 0;
                while (walker.nextNode()) {
                    if (++nodes > 50000) throw new Error('Diagnostic DOM exceeds capture limit');
                    const node = walker.currentNode;
                    const parent = node.parentElement;
                    if (!parent || parent.closest('script,style,noscript,input,textarea,select,form,[contenteditable],iframe,canvas,svg')) continue;
                    if (!parent.checkVisibility({checkOpacity:true, checkVisibilityCSS:true})) continue;
                    const text = node.textContent.trim();
                    size += text.length;
                    if (size > 1000000) throw new Error('Diagnostic text exceeds capture limit');
                    if (text) parts.push(text);
                }
                return parts.join('\n');
            }""")
        if not isinstance(text, str):
            raise AudreError("Browser snapshot did not return text")
        return self.redactor.text(text)

    def screenshot(self, page: Page) -> bytes:
        """Mask inputs, embedded media and credential-shaped text in the current viewport."""
        patterns = [re.escape(value) for value in self.redactor.secrets]
        patterns.append(
            r"(?i:password|passwd|secret|cookie|authorization|api[-_]?key|token|bearer\s|basic\s)"
        )
        return page.screenshot(
            type="png",
            full_page=False,
            animations="disabled",
            timeout=5000,
            mask=[page.locator(self.excluded), page.get_by_text(re.compile("|".join(patterns)))],
        )
