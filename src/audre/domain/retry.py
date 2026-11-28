"""Interpret server retry timing consistently across browser and model transports."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import isfinite


class RetryTiming:
    """Accept finite HTTP delay seconds or dates without inventing a fallback delay."""

    @staticmethod
    def parse(value: str | None) -> float | None:
        """Return server-requested seconds, clamping past dates to an immediate retry."""
        if value is None:
            return None
        if value.isdecimal():
            delay = float(value)
            return delay if isfinite(delay) else None
        try:
            instant = parsedate_to_datetime(value)
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=UTC)
            return max(0.0, (instant - datetime.now(UTC)).total_seconds())
        except TypeError, ValueError, OverflowError:
            return None
