"""Run the configured local Flask reader through a2wsgi and a foreground Uvicorn listener."""

from __future__ import annotations

from flask import Flask

from collections.abc import Callable
import socket
from typing import cast

from a2wsgi import WSGIMiddleware
from a2wsgi.wsgi_typing import WSGIApp
from starlette.types import ASGIApp
import uvicorn

from audre.config.entities import EntityLoader
from audre.config.paths import Setup
from audre.config.credentials import Credentials
from audre.search.service import SearchService
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database
from audre.storage.schema import DatabaseSchema
from audre.web.address import WebAddress
from audre.web.app import create_app


class WebService:
    """Start a validated reader without initializing databases or collection resources."""

    def __init__(
        self, setup: Setup, database: Database, *, credentials: Credentials | None = None
    ) -> None:
        self.setup: Setup = setup
        self.database: Database = database
        self.address: WebAddress = WebAddress.resolve(setup.settings.web)
        if not (setup.paths.config_dir / "audre.toml").is_file():
            raise ConfigurationError("Installation is not initialized; run audre init")
        DatabaseSchema(database).require_current()
        loader = EntityLoader(setup.paths.config_dir)
        entities = {
            path.stem: loader.load(path.stem)
            for path in sorted((setup.paths.config_dir / "entities").glob("*.toml"))
        }
        search = SearchService(setup, database, credentials)
        search.backend.available()
        self.app: Flask = create_app(database, entities, setup.settings.web, search=search)

    def run(self, starting: Callable[[], None] | None = None) -> None:
        """Bind before announcing the URL; release listener and engine on shutdown or failure."""
        family = socket.AF_INET6 if ":" in self.address.host else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    listener.bind((self.address.host, self.address.port))
                    listener.listen(128)
                except OSError as exc:
                    raise ConfigurationError(
                        "Cannot bind the configured web port; check whether it is already in use"
                    ) from exc
                if starting is not None:
                    starting()
                config = uvicorn.Config(
                    cast(ASGIApp, WSGIMiddleware(cast(WSGIApp, self.app))),
                    host=self.address.host,
                    port=self.address.port,
                    proxy_headers=False,
                    access_log=False,
                    reload=False,
                    workers=1,
                    log_config=None,
                    log_level="warning",
                    lifespan="off",
                    server_header=False,
                )
                try:
                    uvicorn.Server(config).run(sockets=[listener])
                except KeyboardInterrupt:
                    pass
        finally:
            self.database.close()
