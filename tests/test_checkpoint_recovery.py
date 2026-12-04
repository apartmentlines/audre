"""Demonstrate real headless native-login recovery through the runner using isolated local sessions."""

from __future__ import annotations

from typing import override

from pathlib import Path

import pytest

from audre.browser.session import BrowserWorker
from audre.config.credentials import Credentials
from audre.domain.contracts import Outcome
from audre.domain.errors import ErrorCategory
from audre.domain.interfaces import BrowserOperations, Site
from audre.domain.registry import Registry
from audre.plans.runner import RunService
from audre.plans.steps import StepLibrary
from audre.storage.tables import RecordRow
from . import test_browser
from . import test_site_login
from .test_runner import ControlledSite, RunnerFixture

local_page = test_browser.local_page
native_headless = test_site_login.native_headless


class ExpiredSite(ControlledSite):
    """Use a real persistent local cookie while keeping source observations deterministic."""

    def __init__(self, url: str) -> None:
        super().__init__("facebook")
        self.mode: str = "auth"
        self.home: str = url
        self.login_url: str = f"{url}/accept"

    @override
    def authenticated(self, browser: BrowserOperations) -> bool:
        browser.navigate(self.home)
        return browser.visible("#authenticated")


@pytest.mark.browser
def test_expired_session_deferral_native_recovery_and_unattended_reuse(
    local_page: str, native_headless: list[str], tmp_path: Path
) -> None:
    """Defer without partial data, recover via native headless fixture and reuse the saved login."""
    fixture = RunnerFixture()
    fixture.set_profile(["collect_facebook"])
    site = ExpiredSite(local_page)
    registry = Registry[Site]("site")
    registry.register(site.name, site)
    service = RunService(
        fixture.setup,
        Credentials(
            {
                "AUDRE_FACEBOOK_USERNAME": "fixture",
                "AUDRE_FACEBOOK_PASSWORD": "rejected fixture password",
            }
        ),
        fixture.writer,
        registry,
        StepLibrary.builtins(registry),
        worker_factory=BrowserWorker,
    )
    try:
        deferred = service.run("default", interactive=False)
        assert deferred.run.outcome == Outcome.DEFERRED
        assert fixture.count(RecordRow) == 0 and native_headless == []
        recovered = service.run("default", interactive=True)
        assert recovered.run.outcome == Outcome.SUCCEEDED, recovered
        assert set(native_headless) == {site.login_url}
        native_calls = len(native_headless)
        assert fixture.count(RecordRow) == 1
        resumed = service.run("default", interactive=False)
        assert resumed.run.outcome == Outcome.SUCCEEDED
        assert resumed.attempts[0].targets[0].publication is not None
        assert resumed.attempts[0].targets[0].publication.unchanged == 1
        assert len(native_headless) == native_calls and site.credentials_attempted == 2
        assert (tmp_path / "fixture.png").is_file()
        warnings = [
            event for event in fixture.events() if event.category == ErrorCategory.AUTHENTICATION
        ]
        assert warnings and all(event.severity == "warning" for event in warnings)
    finally:
        fixture.database.close()
