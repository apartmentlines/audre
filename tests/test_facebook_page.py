"""Keep navigation readiness independent of the enclosing read recovery policy."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Route, TimeoutError as BrowserTimeout

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.sites.facebook_page import FacebookPage
from audre.sites.traversal import TargetDeadline


class BlankPageFixture:
    """Count document requests while checking positive readiness."""

    def __init__(self) -> None:
        self.body: str = ""
        self.navigations: int = 0

    def route(self, route: Route) -> None:
        """Keep every request local and return the selected incomplete page."""
        self.navigations += 1
        route.fulfill(content_type="text/html", body=self.body)


@pytest.mark.browser
def test_facebook_navigation_does_not_multiply_enclosing_read_retries(
    tmp_path: Path,
) -> None:
    """Every missing readiness marker reaches the enclosing recovery policy after one navigation."""
    fixture = BlankPageFixture()
    url = "https://www.facebook.com/groups/123/posts/10/"
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "blank-page", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)

            def ready() -> None:
                """Require a positive marker rather than treating a reload as recovery."""
                browser.wait_visible('button[aria-label="Account"]', timeout_ms=100)

            for body, expected_requests in (
                ('<div hidden><main><div role="dialog"></div></main></div>', 1),
                ("<main>Unrecognized discussion layout</main>", 1),
                ('<main hidden></main><input name="pass" type="password">', 1),
                ('<main hidden></main><canvas width="100" height="100"></canvas>', 1),
                ("<body></body>", 1),
            ):
                fixture.body = body
                fixture.navigations = 0
                with pytest.raises(BrowserTimeout):
                    FacebookPage.navigate(
                        browser,
                        url,
                        ready=ready,
                        deadline=TargetDeadline(30),
                    )
                assert fixture.navigations == expected_requests
