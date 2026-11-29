"""Validate public links without fetching remote content or trusting payload schemes."""

from __future__ import annotations

from urllib.parse import urlsplit


class PublicLink:
    """Allow explicit absolute HTTP(S) links without embedded credentials."""

    @staticmethod
    def validate(value: str | None) -> str | None:
        """Return a usable link or omit malformed, executable and credentialed URLs."""
        if not value or any(character.isspace() or ord(character) < 32 for character in value):
            return None
        if "\\" in value:
            return None
        try:
            parsed = urlsplit(value)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or (parsed.port is not None and not 1 <= parsed.port <= 65535)
            ):
                return None
        except ValueError:
            return None
        return value
