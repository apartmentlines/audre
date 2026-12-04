"""Resolve credentials per command without writing them into os.environ."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

from audre.domain.errors import ConfigurationError

SITE_CREDENTIALS = {
    "facebook": ("AUDRE_FACEBOOK_USERNAME", "AUDRE_FACEBOOK_PASSWORD"),
    "reddit": ("AUDRE_REDDIT_USERNAME", "AUDRE_REDDIT_PASSWORD"),
}
PROVIDER_CREDENTIALS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "google": "GOOGLE_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


class Credentials:
    """Keep resolved values out of automatic representations and diagnostics."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self._values: dict[str, str] = dict(values)

    def get(self, variable: str) -> str | None:
        """Read a fixed variable only at the operation that needs it."""
        return self._values.get(variable)

    def require(self, variable: str) -> str:
        """Require a nonempty credential without exposing its value in errors."""
        value = self.get(variable)
        if not value:
            raise ConfigurationError(f"Missing required credential: {variable}")
        return value

    def redaction_values(self) -> tuple[str, ...]:
        """Return known credential values for the redaction boundary only."""
        names = set(PROVIDER_CREDENTIALS.values())
        names.add("MEILI_MASTER_KEY")
        for pair in SITE_CREDENTIALS.values():
            names.update(pair)
        return tuple(value for name, value in self._values.items() if name in names and value)


class CredentialResolver:
    """Snapshot environment values over exactly one selected dotenv file."""

    def resolve(
        self,
        config_dir: Path,
        env_file: Path | None = None,
        *,
        cwd: Path | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> Credentials:
        """Resolve file values without leaking them to a later shell command.

        :param env_file: Explicit file replacing the optional config-dir default.
        :raises ConfigurationError: If an explicit file is missing or unreadable.
        """
        path = env_file if env_file is not None else config_dir / ".env"
        path = path.expanduser()
        if not path.is_absolute():
            path = (cwd or Path.cwd()) / path
        try:
            with path.open(encoding="utf-8") as stream:
                values = {
                    name: value
                    for name, value in dotenv_values(stream=stream, interpolate=False).items()
                    if value is not None
                }
        except FileNotFoundError as exc:
            if env_file is not None:
                raise ConfigurationError(f"{path}: explicit credential file not found") from exc
            values = {}
        except (OSError, UnicodeError) as exc:
            raise ConfigurationError(f"{path}: cannot read credential file") from exc
        values.update(os.environ if environment is None else environment)
        return Credentials(values)
