"""Run explicit private login with durable warnings and restart verification."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.config.loader import ConfigurationLoader
from audre.config.paths import Setup
from audre.diagnostics.events import EventWriter
from audre.domain.contracts import Event, Outcome
from audre.domain.errors import AudreError, ConfigurationError, ErrorCategory
from audre.domain.interfaces import Site
from audre.domain.registry import Registry
from audre.sites.registry import Sites


class LoginService:
    """Keep interactive login independent of configured plans and collection targets."""

    def __init__(
        self,
        setup: Setup,
        writer: EventWriter,
        sites: Registry[Site] | None = None,
        *,
        worker_factory: Callable[[], BrowserWorker] = BrowserWorker,
    ) -> None:
        self.setup: Setup = setup
        self.writer: EventWriter = writer
        self.sites: Registry[Site] = sites or Sites.builtins()
        self.worker_factory: Callable[[], BrowserWorker] = worker_factory

    @staticmethod
    def storage_directory(state_dir: Path, profile: str, site: str) -> Path:
        """Use the same persistent directory for manual and later automatic login."""
        return state_dir / "browsers" / profile / site

    def run(
        self,
        profile_name: str,
        site_name: str,
        *,
        interactive: bool,
    ) -> Outcome:
        """Open visible login, allow private challenges and prove headless restart reuse."""
        if not interactive:
            raise ConfigurationError("Manual login requires an interactive terminal")
        profile = ConfigurationLoader(self.setup.paths.config_dir).profile(profile_name)
        site = self.sites.resolve(site_name)

        def notify(operation: str) -> None:
            self._event(profile.name, site.name, operation)

        directory = self.storage_directory(self.setup.paths.state_dir, profile.name, site.name)
        try:
            with self.worker_factory() as worker:
                notify("login_started")
                browser = worker.session(
                    directory, PacingPolicy("fast"), settings=self.setup.settings.browser
                )
                browser.manual_login(site.login_url)
                if not site.authenticated(browser):
                    notify("authentication_restart_unverified")
                    return Outcome.AWAITING_LOGIN
                notify("authentication_recovered")
                notify("login_verified")
                return Outcome.SUCCEEDED
        except (KeyboardInterrupt, EOFError) as exc:
            notify("login_cancelled")
            raise AudreError("Login cancelled", ErrorCategory.CANCELLATION) from exc
        except AudreError as exc:
            if exc.category == ErrorCategory.CANCELLATION:
                notify("login_cancelled")
            raise

    def _event(self, profile: str, site: str, operation: str) -> None:
        """Persist only stable, secret-free status labels without page artifacts."""
        success = operation in {"authentication_recovered", "login_verified"}
        cancelled = operation == "login_cancelled"
        started = operation == "login_started"
        labels = {
            "authentication_recovered": "login.recovered",
            "authentication_restart_unverified": "login.unverified",
            "login_started": "login.started",
            "login_verified": "login.verified",
            "login_cancelled": "login.cancelled",
        }
        label = labels[operation]
        self.writer.append(
            Event(
                occurred_at=datetime.now(UTC),
                severity="info" if success or cancelled or started else "warning",
                category=(
                    ErrorCategory.CANCELLATION
                    if cancelled
                    else None if success or started else ErrorCategory.AUTHENTICATION
                ),
                operation=label,
                message=label.replace(".", " "),
                profile=profile,
                site=site,
                outcome=(
                    Outcome.CANCELLED
                    if cancelled
                    else Outcome.SUCCEEDED if success else Outcome.AWAITING_LOGIN
                ),
            )
        )
