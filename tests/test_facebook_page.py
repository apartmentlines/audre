"""Verify bounded blank-page recovery without accepting unverified Facebook content."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Route, TimeoutError as BrowserTimeout

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.sites.facebook_page import FacebookPage
from audre.sites.traversal import TargetDeadline


class BlankPageFixture:
    """Count document requests and discardable source batches during readiness recovery."""

    def __init__(self) -> None:
        self.body = ""
        self.navigations = 0
        self.drains = 0

    def route(self, route: Route) -> None:
        """Keep every request local and return the selected incomplete page."""
        self.navigations += 1
        route.fulfill(content_type="text/html", body=self.body)

    def drain(self) -> list[str]:
        """Expose an interrupted capture that must be discarded before reopening."""
        self.drains += 1
        return ['{"interrupted":true}']


@pytest.mark.browser
def test_facebook_blank_recovery_is_bounded_and_preserves_visible_failures(tmp_path: Path) -> None:
    """Retry only a blank known surface; persistent blanks and all other failures stay failures."""
    fixture = BlankPageFixture()
    url = "https://www.facebook.com/groups/123/posts/10/"
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "blank-page", PacingPolicy("fast")) as browser:
            browser._owned_page().route("**/*", fixture.route)

            def ready() -> None:
                """Require a positive marker rather than treating a reload as recovery."""
                browser.wait_visible('button[aria-label="Account"]', timeout_ms=100)

            for body, expected_requests in (
                ('<div hidden><main><div role="dialog"></div></main></div>', 2),
                ("<main>Unrecognized discussion layout</main>", 1),
                ('<main hidden></main><input name="pass" type="password">', 1),
                ('<main hidden></main><canvas width="100" height="100"></canvas>', 1),
                ("<body></body>", 1),
            ):
                fixture.body = body
                fixture.navigations = fixture.drains = 0
                with pytest.raises(BrowserTimeout):
                    FacebookPage.navigate(
                        browser,
                        url,
                        ready=ready,
                        deadline=TargetDeadline(30),
                        responses=fixture,
                    )
                assert fixture.navigations == expected_requests
                assert fixture.drains == expected_requests - 1
