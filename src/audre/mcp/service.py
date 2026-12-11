"""Compose OAuth and observation-only MCP without starting collection work."""

from __future__ import annotations

from typing import cast

from a2wsgi import WSGIMiddleware
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.types import ASGIApp
import uvicorn

from audre.config.paths import Setup
from audre.config.credentials import Credentials
from audre.mcp.address import ServiceAddress
from audre.mcp.oauth import OAuthApplication, OAuthVerifier
from audre.mcp.observations import ObservationTools
from audre.mcp.transport import ObservationTransport
from audre.storage.database import Database
from audre.storage.schema import DatabaseSchema
from audre.users.service import UserService


class MCPService:
    """Serve independently of profiles, browser sessions, or model providers."""

    def __init__(
        self,
        setup: Setup,
        database: Database,
        *,
        no_auth: bool = False,
        credentials: Credentials | None = None,
    ) -> None:
        self.setup: Setup = setup
        self.database: Database = database
        self.credentials: Credentials | None = credentials
        self.address: ServiceAddress = ServiceAddress.resolve(setup.settings.mcp, no_auth=no_auth)

    def application(self) -> Starlette:
        """Mount OAuth only for authenticated serving; local mode needs no account state."""
        DatabaseSchema(self.database).require_current()
        oauth = (
            None
            if self.address.no_auth
            else OAuthApplication(
                self.database, UserService(self.database, self.setup.paths.config_dir), self.address
            )
        )
        transport = ObservationTransport(
            self.address,
            ObservationTools(
                self.setup,
                self.database,
                no_auth=self.address.no_auth,
                credentials=self.credentials,
            ),
            verifier=OAuthVerifier(oauth.store) if oauth else None,
        )
        app = transport.application()
        if oauth is not None:
            app.router.routes.append(Mount("/", app=cast(ASGIApp, WSGIMiddleware(oauth.wsgi))))
        return app

    def run(self) -> None:
        """Run the ASGI listener in the foreground until interrupted."""
        uvicorn.run(
            self.application(),
            host=self.address.host,
            port=self.address.port,
            proxy_headers=False,
            access_log=False,
            log_level="warning",
        )
