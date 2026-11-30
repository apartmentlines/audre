"""Validate explicit source metadata fields without turning parsing failures into missing values."""

from __future__ import annotations

from datetime import UTC, datetime
import math

from pydantic import JsonValue

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError


class MetadataFields:
    """Provide strict, field-specific failures shared by community source parsers."""

    @staticmethod
    def required(source: JsonObject, field: str) -> JsonValue:
        """Allow explicit null but reject absent fields in a recognized source object."""
        if field not in source:
            raise AudreError(f"Target metadata field {field} is missing from source data")
        return source[field]

    @staticmethod
    def text(value: JsonValue, field: str, *, nonempty: bool = False) -> str | None:
        """Preserve source text and explicitly empty descriptions."""
        if value is None:
            return None
        if not isinstance(value, str) or (nonempty and not value.strip()):
            raise AudreError(f"Target metadata field {field} is not recognized text")
        return value

    @staticmethod
    def timestamp(value: JsonValue, field: str) -> datetime | None:
        """Convert finite source epoch seconds; missing or malformed dates never become null."""
        if value is None:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or (isinstance(value, float) and not math.isfinite(value))
        ):
            raise AudreError(f"Target metadata field {field} is not a valid creation timestamp")
        try:
            return datetime.fromtimestamp(value, UTC)
        except (ValueError, OverflowError, OSError) as exc:
            raise AudreError(
                f"Target metadata field {field} is not a valid creation timestamp"
            ) from exc

    @staticmethod
    def count(value: JsonValue, field: str) -> int | None:
        """Accept exact counts and explicit unavailability, never rounded activity measures."""
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AudreError(f"Target metadata field {field} is not a nonnegative member count")
        return value
