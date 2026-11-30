"""Encode stateless pagination boundaries without treating cursors as authorization."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json

from pydantic import Field, ValidationError

from audre.domain.contracts import Contract, JsonObject
from audre.domain.errors import ConfigurationError


class Cursor(Contract):
    """Versioned, filter-bound keyset position and immutable publication/event horizon."""

    version: int = 1
    kind: str
    fingerprint: str
    horizon: int = Field(ge=0)
    last: int = Field(ge=0)
    position: str | None = Field(default=None, max_length=4096)


class CursorCodec:
    """Validate cursor syntax and scope; callers must always reapply authorization."""

    @staticmethod
    def fingerprint(filters: JsonObject, allowed_entities: frozenset[str] | None) -> str:
        """Bind continuation to its filters and currently effective entity scope."""
        value = {
            "filters": filters,
            "scope": sorted(allowed_entities) if allowed_entities is not None else None,
        }
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def encode(cursor: Cursor) -> str:
        """Serialize a small cursor; no server-side client read state is retained."""
        return base64.urlsafe_b64encode(cursor.model_dump_json().encode()).decode()

    @staticmethod
    def decode(value: str, kind: str, fingerprint: str, maximum: int | None) -> Cursor:
        """Reject malformed, stale-scope or impossible cursors without trusting their contents."""
        try:
            if len(value) > 32768:
                raise ValueError("oversized cursor")
            decoded = base64.b64decode(value, altchars=b"-_", validate=True)
            cursor = Cursor.model_validate_json(decoded)
        except (ValueError, ValidationError, binascii.Error) as exc:
            raise ConfigurationError("Invalid query cursor") from exc
        if cursor.version != 1 or cursor.kind != kind or cursor.fingerprint != fingerprint:
            raise ConfigurationError("Cursor does not match this query or its current permissions")
        if maximum is not None and cursor.horizon > maximum:
            raise ConfigurationError("Cursor belongs to a different or reset database")
        return cursor
