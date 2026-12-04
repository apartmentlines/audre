"""Classify browser failures consistently across capture, read recovery and target replay."""

from __future__ import annotations

import re

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout

from audre.domain.errors import AudreError, ErrorCategory


class BrowserTransportError(AudreError):
    """A recognized transient transport failure that permits a fresh browser on target replay."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Browser transport interrupted ({reason})", ErrorCategory.TRANSIENT)
        self.reason: str = reason


class BrowserFailures:
    """Keep raw driver messages private and use one classification at every retry boundary."""

    @staticmethod
    def transport_reason(message: str) -> str:
        """Extract only known transport codes or recognized response-body lifecycle failures."""
        codes = {
            "NS_BINDING_ABORTED",
            "NS_ERROR_ABORT",
            "NS_ERROR_NET_RESET",
            "NS_ERROR_NET_TIMEOUT",
            "NS_ERROR_NET_EMPTY_RESPONSE",
            "ERR_ABORTED",
            "ERR_CONNECTION_RESET",
            "ERR_TIMED_OUT",
            "ERR_CONNECTION_CLOSED",
        }
        for token in re.findall(r"\b[A-Z][A-Z_]+\b", message):
            if token in codes:
                return token
        if re.search(r"Response body for (?:GET|POST) [^\n]+ was evicted!", message):
            return "body_evicted"
        if message.endswith("Response body is unavailable"):
            return "body_unavailable"
        for phrase, reason in (
            ("No resource with given identifier", "body_evicted"),
            ("No data found for resource", "body_unavailable"),
            ("Response body is not available", "body_unavailable"),
        ):
            if phrase in message:
                return reason
        return "unknown_browser_error"

    @classmethod
    def normalize(cls, error: BaseException) -> AudreError:
        """Preserve explicit categories; retry only recognized timeouts and transport failures."""
        if isinstance(error, AudreError):
            return error
        if isinstance(error, KeyboardInterrupt):
            return AudreError("Profile run cancelled", ErrorCategory.CANCELLATION)
        if isinstance(error, BrowserTimeout):
            return BrowserTransportError("timeout")
        if isinstance(error, BrowserError):
            reason = cls.transport_reason(str(error))
            if reason != "unknown_browser_error":
                return BrowserTransportError(reason)
        return AudreError(f"Unexpected {type(error).__name__}; inspect local diagnostics")
