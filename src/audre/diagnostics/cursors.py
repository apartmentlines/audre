"""Protect event continuations without exposing global event positions to clients."""

from __future__ import annotations

from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from pydantic import ValidationError

from audre.domain.event_queries import EventPosition
from audre.domain.errors import ConfigurationError
from audre.storage.tables import EventStreamRow


class EventCursorCodec:
    """Authenticate and encrypt generation/filter/principal-bound event positions."""

    def __init__(self, state: EventStreamRow, fingerprint: str) -> None:
        self.generation: UUID = UUID(state.generation)
        self.maximum: int = state.high_water
        self.fingerprint: str = fingerprint
        self.cipher: Fernet = Fernet(state.cursor_key.encode("ascii"))

    def encode(self, last: int, horizon: int | None = None) -> str:
        """Seal a snapshot page or a future-facing resume position."""
        position = EventPosition(
            kind="stream" if horizon is None else "snapshot",
            generation=self.generation,
            fingerprint=self.fingerprint,
            last=last,
            horizon=horizon,
        )
        return self.cipher.encrypt(position.model_dump_json().encode()).decode("ascii")

    def decode(self, token: str, *, snapshot: bool) -> EventPosition:
        """Reject forged, stale or cross-scope positions with a safe public error."""
        try:
            if len(token) > 4096:
                raise ValueError("oversized token")
            position = EventPosition.model_validate_json(self.cipher.decrypt(token.encode("ascii")))
            if (
                position.kind != ("snapshot" if snapshot else "stream")
                or position.generation != self.generation
                or position.fingerprint != self.fingerprint
                or position.last > self.maximum
                or (position.horizon is not None and position.horizon > self.maximum)
            ):
                raise ValueError("incompatible position")
        except (InvalidToken, ValidationError, ValueError, UnicodeError) as exc:
            raise ConfigurationError(
                "Event cursor is invalid for this query and current permissions"
            ) from exc
        return position
