"""Persist explicitly enabled browser evidence before an attempt's contexts close."""

from __future__ import annotations

from audre.config.settings import DiagnosticsSettings

from datetime import UTC, datetime
import json
import logging

from audre.browser.evidence import BrowserEvidence
from audre.browser.session import BrowserSession
from audre.config.paths import Setup
from audre.diagnostics.artifacts import ArtifactStore
from audre.diagnostics.events import EventWriter
from audre.domain.contracts import ArtifactReference, Event, PlanAttempt, ProfileRun
from audre.domain.interfaces import Site
from audre.domain.registry import Registry
from audre.sites.login import FormLoginSite


class BrowserDiagnostics:
    """Capture the final owned page and action history without changing the plan outcome."""

    def __init__(self, setup: Setup, writer: EventWriter) -> None:
        self.settings: DiagnosticsSettings = setup.settings.diagnostics
        self.writer: EventWriter = writer
        self.store: ArtifactStore = ArtifactStore(
            setup.paths.state_dir, writer.database, self.settings, writer.redactor
        )
        self.capture: BrowserEvidence = BrowserEvidence(writer.redactor)

    def finish(
        self,
        browsers: dict[str, BrowserSession],
        sites: Registry[Site],
        run: ProfileRun,
        attempt: PlanAttempt,
    ) -> None:
        """Record per-site availability, including disabled or unsafe page capture."""
        if not (self.settings.snapshots or self.settings.screenshots or self.settings.traces):
            return
        for name, browser in browsers.items():
            artifacts: list[ArtifactReference] = []
            unavailable: list[str] = []
            now = datetime.now(UTC)
            try:
                if self.settings.traces and browser.trace is not None:
                    artifacts.append(
                        self.store.write_text(
                            "trace", json.dumps(browser.trace.document()), now, run_id=run.id
                        )
                    )
                if self.settings.snapshots or self.settings.screenshots:
                    site = sites.resolve(name)
                    if not isinstance(site, FormLoginSite):
                        unavailable.append("Site has no passive authenticated capture marker")
                    else:
                        page = browser.owned_page()
                        self.capture.require_safe_page(
                            page, site.login_url, site.authenticated_selector, site.challenge_paths
                        )
                        if self.settings.snapshots:
                            artifacts.append(
                                self.store.write_text(
                                    "snapshot", self.capture.snapshot(page), now, run_id=run.id
                                )
                            )
                        if self.settings.screenshots:
                            artifacts.append(
                                self.store.write_screenshot(
                                    self.capture.screenshot(page), now, run_id=run.id
                                )
                            )
            except Exception as exc:
                unavailable.append(f"Page evidence unavailable: {type(exc).__name__}")
            try:
                self.writer.emit(
                    Event(
                        occurred_at=now,
                        run_id=run.id,
                        attempt_id=attempt.id,
                        profile=run.profile,
                        plan=attempt.plan,
                        entities=attempt.entities,
                        site=name,
                        severity="warning" if unavailable else "info",
                        operation="browser.evidence",
                        message="Opt-in browser diagnostic capture",
                        artifacts=artifacts,
                        details={"unavailable": [item for item in unavailable]},
                    )
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    f"Cannot record browser evidence: {type(exc).__name__}"
                )
