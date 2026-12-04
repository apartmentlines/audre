"""Explicit component registration with no filesystem/plugin discovery."""

from __future__ import annotations

import re

from audre.domain.errors import ConfigurationError
from audre.domain.interfaces import Provider, Site, StepImplementation


class Registry[T]:
    """Register named implementations and reject ambiguous or missing references."""

    def __init__(self, kind: str) -> None:
        self.kind: str = kind
        self._entries: dict[str, T] = {}

    def register(self, name: str, implementation: T) -> None:
        """Register one implementation under a stable logical name.

        :raises ConfigurationError: If the name is invalid or already registered.
        """
        if len(name) > 100 or re.fullmatch(r"[a-z][a-z0-9_-]*", name) is None:
            raise ConfigurationError(f"Invalid {self.kind} name: {name!r}")
        if name in self._entries:
            raise ConfigurationError(f"Duplicate {self.kind} registration: {name}")
        self._entries[name] = implementation

    def resolve(self, name: str) -> T:
        """Resolve one explicit reference.

        :raises ConfigurationError: If the component is not registered.
        """
        try:
            return self._entries[name]
        except KeyError as exc:
            raise ConfigurationError(f"Unknown {self.kind}: {name}") from exc

    def names(self) -> tuple[str, ...]:
        """Return deterministic available names without mutable registry access."""
        return tuple(sorted(self._entries))


class Components:
    """Independent site, step and provider registries for one application."""

    def __init__(self) -> None:
        self.sites: Registry[Site] = Registry[Site]("site")
        self.steps: Registry[StepImplementation] = Registry[StepImplementation]("step")
        self.providers: Registry[Provider] = Registry[Provider]("provider")
