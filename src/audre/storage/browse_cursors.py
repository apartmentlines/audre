"""Encode bounded, scope-bound chronological positions separately from MCP cursors."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from typing import Literal, Self

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from audre.domain.browse import BrowseError, BrowseRequest
from audre.domain.contracts import Contract


class BrowseCursor(Contract):
    """Bind a timestamp/null/ID position to one entity's current publication boundary."""

    version: Literal[1] = 1
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    watermark: int = Field(ge=0, strict=True)
    null_bucket: Literal[0, 1]
    timestamp: AwareDatetime | None
    record_id: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def consistent_position(self) -> Self:
        """Require an explicit null bucket consistent with the selected timestamp."""
        if (self.null_bucket == 1) != (self.timestamp is None):
            raise ValueError("cursor timestamp contradicts null bucket")
        return self


class BrowseCursorCodec:
    """Validate untrusted navigation tokens; cursors confer no access privileges."""

    MAX_CHARACTERS: int = 4096

    @staticmethod
    def fingerprint(request: BrowseRequest, database_identity: str) -> str:
        """Bind installation, view, target, filters, ordering, size and thread entry point."""
        scope = request.model_dump(mode="json", exclude={"cursor", "focus"})
        scope["database"] = database_identity
        return hashlib.sha256(
            json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    @classmethod
    def encode(cls, cursor: BrowseCursor) -> str:
        """Emit URL-safe JSON without disclosing database credentials or paths."""
        token = base64.urlsafe_b64encode(cursor.model_dump_json().encode()).decode().rstrip("=")
        if len(token) > cls.MAX_CHARACTERS:
            raise BrowseError("Cursor is too large; restart this view.")
        return token

    @classmethod
    def decode(cls, token: str, fingerprint: str, watermark: int) -> BrowseCursor:
        """Reject malformed, changed-scope and stale navigation with distinct outcomes."""
        try:
            if not 1 <= len(token) <= cls.MAX_CHARACTERS:
                raise ValueError("invalid token size")
            data = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
            cursor = BrowseCursor.model_validate_json(data, strict=True)
            if cursor.fingerprint != fingerprint:
                raise ValueError("scope mismatch")
        except (ValueError, ValidationError, binascii.Error) as exc:
            raise BrowseError(
                "Invalid cursor for this view; reset the filters or restart."
            ) from exc
        if cursor.watermark != watermark:
            raise BrowseError("Data changed while browsing; restart this filtered view.", "stale")
        return cursor
