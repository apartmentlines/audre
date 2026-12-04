"""Run the configured local Flask reader through a2wsgi and a foreground Uvicorn listener."""

from __future__ import annotations

from flask import Flask

from collections.abc import Callable
from pathlib import Path
import socket
from typing import cast

from a2wsgi import WSGIMiddleware
from a2wsgi.wsgi_typing import WSGIApp
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import SQLAlchemyError
from starlette.types import ASGIApp
import uvicorn

from audre.config.entities import EntityLoader
from audre.config.paths import Setup
from audre.config.credentials import Credentials
from audre.search.service import SearchService
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database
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
        self.validate_database()
        loader = EntityLoader(setup.paths.config_dir)
        entities = {
            path.stem: loader.load(path.stem)
            for path in sorted((setup.paths.config_dir / "entities").glob("*.toml"))
        }
        search = SearchService(setup, database, credentials)
        search.backend.available()
        self.app: Flask = create_app(database, entities, setup.settings.web, search=search)

    def validate_database(self) -> None:
        """Require a real initialized database at packaged migration head without creating it."""
        url = self.database.engine.url
        if url.get_backend_name() == "sqlite" and (
            not url.database or not Path(url.database).is_file()
        ):
            raise ConfigurationError(
                "Database file does not exist; initialization is required. "
                + "Run audre init with the same directory flags"
            )
        try:
            scripts = ScriptDirectory.from_config(self.database.migration_config())
            with self.database.engine.connect() as connection:
                current = set(MigrationContext.configure(connection).get_current_heads())
        except SQLAlchemyError as exc:
            raise ConfigurationError(
                "Database unavailable; check configuration and run audre init"
            ) from exc
        self.validate_revisions(current, scripts)

    @staticmethod
    def validate_revisions(current: set[str], scripts: ScriptDirectory) -> None:
        """Distinguish absent migration metadata, older schemas and unknown revisions."""
        expected = set(scripts.get_heads())
        if current == expected:
            return
        if not current:
            raise ConfigurationError(
                "Database has no migration revision recorded; initialization cannot be verified. "
                + "Run audre init with the same directory flags"
            )
        recorded = ", ".join(sorted(current))
        required = ", ".join(sorted(expected))
        known = {revision.revision for revision in scripts.walk_revisions()}
        if not current <= known:
            raise ConfigurationError(
                f"Database revision {recorded} is not recognized by this Audre version "
                + f"(required: {required}). Use an Audre version that supports this database"
            )
        raise ConfigurationError(
            f"Database upgrade required (current revision: {recorded}; required: {required}). "
            + "Run audre init with the same directory flags to apply pending database migrations"
        )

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
