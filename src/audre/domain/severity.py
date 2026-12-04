"""Define shared recording and viewing thresholds for structured events."""

from __future__ import annotations

from typing import override

import logging
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BeforeValidator


class Severity(StrEnum):
    """Normalize levels and compare them without lexical ordering."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    @classmethod
    @override
    def _missing_(cls, value: object) -> Severity | None:
        """Accept case-insensitive levels and the documented warn alias."""
        if isinstance(value, str):
            normalized = value.lower()
            if normalized == "warn":
                normalized = "warning"
            return next((level for level in cls if level.value == normalized), None)
        return None

    @property
    def rank(self) -> int:
        """Return the matching Python logging priority."""
        return {
            self.DEBUG: logging.DEBUG,
            self.INFO: logging.INFO,
            self.WARNING: logging.WARNING,
            self.ERROR: logging.ERROR,
        }[self]

    def includes(self, severity: Severity | str) -> bool:
        """Return whether an event meets this minimum threshold."""
        return Severity(severity).rank >= self.rank

    @classmethod
    def from_logging(cls, level: int) -> Severity:
        """Map library levels, including CRITICAL, to the four event levels."""
        return next((item for item in reversed(cls) if level >= item.rank), cls.DEBUG)

    @classmethod
    def normalize(cls, value: object) -> str:
        """Validate a level and return its canonical wire spelling."""
        return cls(value).value


type SeverityName = Annotated[
    Literal["debug", "info", "warning", "error"], BeforeValidator(Severity.normalize)
]
