"""Normalize service failures without conflating login warnings with errors."""

from __future__ import annotations

from enum import StrEnum


class ErrorCategory(StrEnum):
    """Stable categories for adapter outcomes and persistent diagnostics."""

    CONFIGURATION = "configuration"
    TRANSIENT = "transient"
    EXHAUSTED = "exhausted_retries"
    HARD = "hard_failure"
    AUTHENTICATION = "authentication_warning"
    CANCELLATION = "cancellation"
    RATE_LIMIT = "rate_limit"


class AudreError(Exception):
    """A normalized error with a safe public description.

    :param message: Credential-free explanation suitable for the caller.
    :param category: Failure or interruption classification.
    :param retry_after: Optional server-requested delay in seconds.
    """

    def __init__(
        self,
        message: str,
        category: ErrorCategory = ErrorCategory.HARD,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        if retry_after is not None and retry_after < 0:
            raise ValueError("retry_after must be nonnegative")
        self.category: ErrorCategory = category
        self.retry_after: float | None = retry_after


class ConfigurationError(AudreError):
    """Configuration rejection before execution begins."""

    def __init__(self, message: str) -> None:
        super().__init__(message, ErrorCategory.CONFIGURATION)


class RateLimitInterrupted(AudreError):
    """Unwind an interrupted read to its browser-owned cooldown recovery boundary."""

    def __init__(self) -> None:
        super().__init__("Site traffic is paused for rate-limit recovery", ErrorCategory.RATE_LIMIT)


class AuthenticationRequired(AudreError):
    """Recoverable login interruption, counted as a warning."""

    def __init__(self, message: str, *, site: str | None = None) -> None:
        super().__init__(message, ErrorCategory.AUTHENTICATION)
        self.site: str | None = site
