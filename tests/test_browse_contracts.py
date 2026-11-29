"""Verify chronological request and cursor invariants before database selection."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import json

from pydantic import ValidationError
import pytest

from audre.domain.browse import BrowseError, BrowseRequest
from audre.storage.browse_cursors import BrowseCursor, BrowseCursorCodec


@pytest.mark.parametrize(
    "values",
    [
        {"since": "2026-01-01"},
        {"since": "2026-01-01T12:00:00"},
        {"since": "2026-02-01T00:00:00Z", "until": "2026-01-01T00:00:00Z"},
        {"since": "2026-01-01T00:00:00Z", "until": "2026-01-01T00:00:00Z"},
        {"page_size": 0},
        {"page_size": 201},
        {"cursor": "x" * 4097},
        {"order": "random"},
        {"time_field": "retrieved"},
        {"view": "thread"},
        {"thread_id": 3},
        {"focus": 3},
        {"view": "thread", "thread_id": 1, "focus": 3, "cursor": "token"},
        {"view": "thread", "thread_id": 1, "since": "2026-01-01T00:00:00Z"},
    ],
)
def test_invalid_browse_requests(values: dict[str, object]) -> None:
    """Bad dates and contradictory navigation fail rather than silently changing scope."""
    with pytest.raises(ValidationError):
        BrowseRequest.model_validate({"entity": "example", **values})


def test_bounds_normalize_to_utc() -> None:
    """Equivalent instants have a consistent cursor fingerprint."""
    request = BrowseRequest.model_validate(
        {"entity": "example", "since": "2026-01-01T05:00:00+05:00"}
    )
    assert request.since == datetime(2026, 1, 1, tzinfo=UTC)
    assert request.since is not None and request.since.tzinfo is UTC


@pytest.mark.parametrize("timestamp", [None, datetime(2026, 1, 1, tzinfo=UTC)])
def test_cursor_roundtrip_and_stale_watermark(timestamp: datetime | None) -> None:
    """Null and dated positions retain exact entity boundary and ID ordering values."""
    fingerprint = BrowseCursorCodec.fingerprint(BrowseRequest(entity="example"), "db-one")
    cursor = BrowseCursor(
        fingerprint=fingerprint,
        watermark=7,
        null_bucket=1 if timestamp is None else 0,
        timestamp=timestamp,
        record_id=23,
    )
    token = BrowseCursorCodec.encode(cursor)
    assert BrowseCursorCodec.decode(token, fingerprint, 7) == cursor
    with pytest.raises(BrowseError, match="Data changed") as captured:
        BrowseCursorCodec.decode(token, fingerprint, 8)
    assert captured.value.kind == "stale"
    with pytest.raises(BrowseError, match="Invalid cursor"):
        BrowseCursorCodec.decode(token, "0" * 64, 7)


@pytest.mark.parametrize(
    "values",
    [
        {"entity": "other"},
        {"target": "target"},
        {"time_field": "content_changed"},
        {"since": "2026-01-01T00:00:00Z"},
        {"until": "2026-02-01T00:00:00Z"},
        {"order": "asc"},
        {"page_size": 1},
        {"view": "chronological"},
        {"view": "thread", "thread_id": 2},
    ],
)
def test_cursor_binds_every_selection(values: dict[str, object]) -> None:
    """Changing a filter cannot silently reuse a continuation from another selection."""
    original = BrowseRequest(entity="example")
    changed = BrowseRequest.model_validate({**original.model_dump(), **values})
    assert BrowseCursorCodec.fingerprint(original, "db-one") != BrowseCursorCodec.fingerprint(
        changed, "db-one"
    )
    assert BrowseCursorCodec.fingerprint(original, "db-one") != BrowseCursorCodec.fingerprint(
        original, "db-two"
    )


@pytest.mark.parametrize("token", ["", "x" * 4097, "@@", "e30", "bnVsbA", "a", " a "])
def test_malformed_cursor(token: str) -> None:
    """Oversized, invalid base64 and structurally invalid JSON receive safe errors."""
    with pytest.raises(BrowseError) as captured:
        BrowseCursorCodec.decode(token, "0" * 64, 0)
    assert captured.value.kind == "invalid"


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 2},
        {"watermark": -1},
        {"record_id": 0},
        {"record_id": True},
        {"record_id": "23"},
        {"null_bucket": 0},
        {"unknown": "field"},
        {"timestamp": "2026-01-01T00:00:00"},
        {"null_bucket": 2},
    ],
)
def test_cursor_validates_decoded_fields(changes: dict[str, object]) -> None:
    """Untrusted decoded values obey the same typed position invariants."""
    values = {
        "version": 1,
        "fingerprint": "0" * 64,
        "watermark": 0,
        "record_id": 23,
        "null_bucket": 1,
        "timestamp": None,
        **changes,
    }
    token = base64.urlsafe_b64encode(json.dumps(values).encode()).decode()
    with pytest.raises(BrowseError):
        BrowseCursorCodec.decode(token, "0" * 64, 0)
