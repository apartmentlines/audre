"""Read TOML with source context and resolve logical names inside a setup."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from audre.domain.contracts import Plan, Profile
from audre.domain.errors import ConfigurationError


class TomlLoader:
    """Load typed documents without exposing secret input values in errors."""

    def read(self, path: Path, *, optional: bool = False) -> dict[str, object]:
        """Read one TOML document without searching other directories.

        :raises ConfigurationError: For unreadable or malformed explicit files.
        """
        try:
            with path.open("rb") as stream:
                return tomllib.load(stream)
        except FileNotFoundError as exc:
            if optional:
                return {}
            raise ConfigurationError(f"{path}: file not found") from exc
        except tomllib.TOMLDecodeError as exc:
            raise ConfigurationError(f"{path}: invalid TOML at line {exc.lineno}") from exc
        except OSError as exc:
            raise ConfigurationError(f"{path}: cannot read configuration ({exc.strerror})") from exc

    def load[T: BaseModel](self, path: Path, schema: type[T], *, optional: bool = False) -> T:
        """Validate one document while preserving file and field context."""
        return self.validate(path, schema, self.read(path, optional=optional))

    def validate[T: BaseModel](self, path: Path, schema: type[T], values: object) -> T:
        """Validate loaded or merged data without including rejected input values."""
        try:
            return schema.model_validate(values)
        except ValidationError as exc:
            fields = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or '<document>'}: {error['msg']}"
                for error in exc.errors(include_input=False, include_url=False)
            )
            raise ConfigurationError(f"{path}: {fields}") from exc


class ConfigurationLoader:
    """Resolve profile, plan and entity names under one chosen configuration root."""

    def __init__(self, config_dir: Path) -> None:
        self.config_dir: Path = config_dir.resolve()
        self.toml: TomlLoader = TomlLoader()

    def path(self, category: Literal["profiles", "plans", "entities"], name: str) -> Path:
        """Resolve an identifier and reject traversal, including escaping symlinks."""
        if len(name) > 100 or re.fullmatch(r"[a-z][a-z0-9_-]*", name) is None:
            raise ConfigurationError(f"Invalid {category} name: {name!r}")
        path = self.config_dir / category / f"{name}.toml"
        if not path.resolve().is_relative_to(self.config_dir):
            raise ConfigurationError(f"{path}: configuration reference escapes the setup")
        return path

    def profile(self, name: str) -> Profile:
        """Load a profile whose declared identity agrees with its filename."""
        path = self.path("profiles", name)
        profile = self.toml.load(path, Profile)
        self.check_identity(path, name, profile.name)
        return profile

    def plan(self, name: str) -> Plan:
        """Load a plan without contacting sites or requiring unselected plans."""
        path = self.path("plans", name)
        plan = self.toml.load(path, Plan)
        self.check_identity(path, name, plan.name)
        return plan

    def check_identity(self, path: Path, expected: str, actual: str) -> None:
        """Reject aliases that could create conflicting identity namespaces."""
        if actual != expected:
            raise ConfigurationError(f"{path}: name must match filename stem {expected!r}")
