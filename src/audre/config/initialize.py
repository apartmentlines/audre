"""Create an isolated private setup without replacing existing user files or data."""

from __future__ import annotations

import json
import os
from importlib.resources import files
from pathlib import Path

from pydantic import Field

from audre.config.paths import ApplicationPaths, DirectoryOverrides, PathResolver
from audre.domain.contracts import Contract
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database
from audre.storage.schema import DatabaseSchema, DatabaseUpdate


class InitializationResult(Contract):
    """Describe completed filesystem and migration work without exposing credentials."""

    paths: dict[str, str]
    created: list[str] = Field(default_factory=list)
    preserved: list[str] = Field(default_factory=list)
    database_initialized: bool = False
    database_update: DatabaseUpdate | None = None
    next_steps: list[str] = Field(default_factory=list)


class Initializer:
    """Generate complete templates and initialize the selected database through Alembic."""

    template_paths: tuple[str, ...] = (
        ".env.example",
        "entities/facebook_groups.toml",
        "entities/reddit_subreddits.toml",
        "plans/collect_facebook.toml",
        "plans/collect_reddit.toml",
        "profiles/default.toml",
    )

    def __init__(self, resolver: PathResolver | None = None) -> None:
        self.resolver: PathResolver = resolver or PathResolver()

    def initialize(self, overrides: DirectoryOverrides | None = None) -> InitializationResult:
        """Scaffold new configuration and bootstrap empty storage without upgrading existing data."""
        setup = self.resolver.resolve(overrides)
        paths = setup.paths
        result = InitializationResult(
            paths={
                "config": str(paths.config_dir),
                "data": str(paths.data_dir),
                "state": str(paths.state_dir),
                "cache": str(paths.cache_dir),
            }
        )
        for directory in (paths.config_dir, paths.data_dir, paths.state_dir, paths.cache_dir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._write(paths.config_dir / "audre.toml", self._application_template(paths), result)
        if str(paths.config_dir / "audre.toml") in result.created:
            result.next_steps = [
                "Configure targets in the selected starter plans.",
                "Configure optional site credentials or use manual login when available.",
                "Configure model defaults only for steps that call models.",
            ]
            templates = files("audre.config").joinpath("templates")
            for relative in self.template_paths:
                self._write(
                    paths.config_dir / relative, templates.joinpath(relative).read_text(), result
                )
        else:
            result.preserved.extend(
                str(paths.config_dir / relative)
                for relative in self.template_paths
                if (paths.config_dir / relative).is_file()
            )
        database = Database(paths.database_url(setup.settings))
        try:
            result.database_update = DatabaseSchema(database).upgrade(bootstrap=True)
            result.database_initialized = True
        finally:
            database.close()
        return result

    def _write(self, path: Path, content: str, result: InitializationResult) -> None:
        """Use exclusive creation so reruns and concurrent initializers cannot overwrite edits."""
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if not path.is_file():
                raise ConfigurationError(f"{path}: expected a configuration file") from None
            result.preserved.append(str(path))
            return
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
        result.created.append(str(path))

    def _application_template(self, paths: ApplicationPaths) -> str:
        """Render absolute paths with TOML-compatible escaped string values."""
        path_lines = "\n".join(
            f"{name} = {json.dumps(str(value))}"
            for name, value in paths.saved().model_dump().items()
        )
        tail = files("audre.config").joinpath("templates/application.toml").read_text()
        return f"[paths]\n{path_lines}\n\n{tail}"
