"""Validate listener and advertised URLs separately for OAuth and local development."""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl

from audre.config.settings import MCPSettings
from audre.domain.errors import ConfigurationError


@dataclass(frozen=True)
class ServiceAddress:
    """Keep external identifiers independent of reverse-proxy request headers."""

    host: str
    port: int
    origin: str
    no_auth: bool

    @property
    def resource(self) -> str:
        """Advertise the canonical MCP resource identifier."""
        return f"{self.origin}/mcp"

    @classmethod
    def resolve(cls, settings: MCPSettings, *, no_auth: bool = False) -> ServiceAddress:
        """Require a public HTTPS origin or an explicit loopback-only local invocation."""
        if no_auth:
            try:
                address = ip_address(settings.listen_address)
            except ValueError as exc:
                raise ConfigurationError(
                    "No-auth MCP requires a literal loopback listener IP"
                ) from exc
            if not address.is_loopback:
                raise ConfigurationError("No-auth MCP requires a loopback listener")
            host = f"[{address}]" if address.version == 6 else str(address)
            origin = f"http://{host}:{settings.port}"
        else:
            origin = settings.public_base_url or ""
            try:
                parsed = urlsplit(origin)
                valid = (
                    parsed.scheme == "https"
                    and parsed.hostname
                    and not parsed.username
                    and not parsed.password
                    and parsed.path in {"", "/"}
                    and not parsed.query
                    and not parsed.fragment
                    and not any(character.isspace() for character in origin)
                    and parsed.port != 0
                )
            except ValueError:
                valid = False
            if not valid:
                raise ConfigurationError(
                    "MCP serving requires a public HTTPS origin without a path"
                )
            origin = str(AnyHttpUrl(origin)).rstrip("/")
        return cls(settings.listen_address, settings.port, origin, no_auth)
