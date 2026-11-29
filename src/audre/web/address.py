"""Enforce a literal loopback listener and local Host/Origin request boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

from audre.config.settings import WebSettings
from audre.domain.browse import BrowseError
from audre.domain.errors import ConfigurationError


@dataclass(frozen=True)
class WebAddress:
    """Describe one unauthenticated local reader without trusting forwarded headers."""

    host: str
    port: int

    @classmethod
    def resolve(cls, settings: WebSettings) -> WebAddress:
        """Reject nonliteral and nonloopback binds only when starting the web feature."""
        try:
            address = ip_address(settings.listen_address)
        except ValueError as exc:
            raise ConfigurationError("Web serving requires a literal loopback IP address") from exc
        if not address.is_loopback:
            raise ConfigurationError("Web serving requires a loopback listener")
        return cls(str(address), settings.port)

    @property
    def origin(self) -> str:
        """Format a usable local origin, including IPv6 brackets when necessary."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    def validate(self, host: str, origin: str | None) -> None:
        """Permit local navigation, rejecting foreign/null origins and DNS rebinding hosts."""
        if not self._allowed(f"http://{host}") or (
            origin is not None and not self._allowed(origin)
        ):
            raise BrowseError("This reader accepts local requests only.")

    def _allowed(self, value: str) -> bool:
        """Compare canonical host/port without accepting paths, credentials or proxy hints."""
        if any(character.isspace() or ord(character) < 32 for character in value) or "\\" in value:
            return False
        try:
            parsed = urlsplit(value)
            return (
                parsed.scheme == "http"
                and parsed.hostname in {self.host, "127.0.0.1", "::1", "localhost"}
                and (parsed.port or 80) == self.port
                and parsed.username is None
                and parsed.password is None
                and not parsed.path
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            return False
