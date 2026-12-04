"""Resolve installation paths with explicit, saved and native precedence."""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

from platformdirs import PlatformDirs
from sqlalchemy import URL

from audre.config.loader import TomlLoader
from audre.config.settings import ApplicationSettings, SavedPaths


@dataclass(frozen=True)
class DirectoryOverrides:
    """Invocation or shell defaults, resolved relative to the invocation cwd."""

    config_dir: Path | None = None
    data_dir: Path | None = None
    state_dir: Path | None = None
    cache_dir: Path | None = None

    def inherit(self, defaults: DirectoryOverrides) -> DirectoryOverrides:
        """Overlay command flags without mutating shell defaults."""
        return DirectoryOverrides(
            **{
                field.name: (
                    getattr(self, field.name)
                    if getattr(self, field.name) is not None
                    else getattr(defaults, field.name)
                )
                for field in fields(self)
            }
        )


@dataclass(frozen=True)
class ApplicationPaths:
    """Fully resolved paths for exactly one invocation."""

    config_dir: Path
    data_dir: Path
    state_dir: Path
    cache_dir: Path

    def saved(self) -> SavedPaths:
        """Return only the locations persisted by initialization."""
        return SavedPaths(
            data_dir=self.data_dir, state_dir=self.state_dir, cache_dir=self.cache_dir
        )

    def database_url(self, settings: ApplicationSettings) -> str | URL:
        """Use the explicit URL or derive SQLite from the current data directory."""
        if settings.database.url is not None:
            return settings.database.url
        return URL.create("sqlite", database=str(self.data_dir / "audre.sqlite3"))


@dataclass(frozen=True)
class Setup:
    """Settings and paths resolved from the same installation."""

    paths: ApplicationPaths
    settings: ApplicationSettings


class PathResolver:
    """Use platformdirs without changing process-wide environment variables."""

    def __init__(self, cwd: Path | None = None, defaults: ApplicationPaths | None = None) -> None:
        self.cwd: Path = (cwd or Path.cwd()).resolve()
        native = PlatformDirs("audre", appauthor=False)
        self.defaults: ApplicationPaths = defaults or ApplicationPaths(
            config_dir=native.user_config_path,
            data_dir=native.user_data_path,
            state_dir=native.user_state_path,
            cache_dir=native.user_cache_path,
        )

    def absolute(self, path: Path) -> Path:
        """Normalize explicit paths against a stable invocation working directory."""
        path = path.expanduser()
        return (path if path.is_absolute() else self.cwd / path).resolve()

    def resolve(self, overrides: DirectoryOverrides | None = None) -> Setup:
        """Discover configuration first, then apply CLI > saved > native paths."""
        overrides = overrides or DirectoryOverrides()
        config = self.absolute(overrides.config_dir or self.defaults.config_dir)
        settings = TomlLoader().load(config / "audre.toml", ApplicationSettings, optional=True)
        resolved = {
            name: self.absolute(
                getattr(overrides, name)
                or getattr(settings.paths, name)
                or getattr(self.defaults, name)
            )
            for name in ("data_dir", "state_dir", "cache_dir")
        }
        return Setup(paths=ApplicationPaths(config_dir=config, **resolved), settings=settings)
