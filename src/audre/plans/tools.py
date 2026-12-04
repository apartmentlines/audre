"""Describe registered tool contracts independently of step library composition."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

from audre.domain.contracts import Contract
from audre.domain.interfaces import StepImplementation


class EmptySettings(Contract):
    """Explicitly declare that an operation accepts no settings."""


@dataclass(frozen=True)
class RegisteredTool:
    """Expose an explicitly registered operation with its description and typed settings."""

    implementation: StepImplementation
    description: str
    settings_type: type[BaseModel] = EmptySettings
    sites: frozenset[str] = frozenset()
    retry_safe: bool = False
