"""Read scoped publication and paginated feed evidence from the caller's snapshot."""

from __future__ import annotations

import base64
import binascii
import hashlib
from datetime import datetime
from typing import Literal

from pydantic import Field, ValidationError
from sqlalchemy import func, select, true, tuple_, union
from sqlalchemy.orm import Session

from audre.analytics.contracts import AnalyticsRequest
from audre.analytics.results import FeedEvidence
from audre.domain.browse import BrowseError
from audre.domain.contracts import Contract
from audre.storage.tables import FeedTrackingRow, PublicationRow, RecordObservationRow, RecordRow


class FeedCursor(Contract):
    """Bind a compact composite feed position to the installation, request and boundary."""

    version: Literal[1] = 1
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    watermark: int = Field(ge=0, strict=True)
    entity: str = Field(min_length=1, max_length=100)
    site: str = Field(min_length=1, max_length=100)
    target_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    feed: str = Field(min_length=1, max_length=20)


class FreshnessQueries:
    """Keep freshness all-time within the selected entity/target, separate from source dates."""

    PAGE_SIZE: int = 100

    @staticmethod
    def latest(session: Session, request: AnalyticsRequest) -> datetime | None:
        """Include successful record observations and verified empty feeds."""
        observations = (
            select(RecordObservationRow.publication_id)
            .join(RecordRow, RecordRow.id == RecordObservationRow.record_id)
            .where(true() if request.entity is None else RecordRow.entity == request.entity)
        )
        feeds = select(FeedTrackingRow.publication_id).where(
            true() if request.entity is None else FeedTrackingRow.entity == request.entity
        )
        if request.target is not None:
            observations = observations.where(RecordRow.target == request.target)
            feeds = feeds.where(FeedTrackingRow.target == request.target)
        return session.scalar(
            select(func.max(PublicationRow.published_at)).where(
                PublicationRow.id.in_(union(observations, feeds))
            )
        )

    @classmethod
    def feeds(
        cls,
        session: Session,
        request: AnalyticsRequest,
        watermark: int,
        database_identity: str,
        cursor: str | None,
    ) -> tuple[list[FeedEvidence], str | None]:
        """Page feed metadata with full target values while keeping payloads and HTML bounded."""
        fingerprint = hashlib.sha256(
            (database_identity + "\nanalytics-feeds\n" + request.model_dump_json()).encode()
        ).hexdigest()
        statement = (
            select(FeedTrackingRow, PublicationRow.published_at)
            .join(PublicationRow, PublicationRow.id == FeedTrackingRow.publication_id)
            .where(true() if request.entity is None else FeedTrackingRow.entity == request.entity)
        )
        if request.target is not None:
            statement = statement.where(FeedTrackingRow.target == request.target)
        key = (
            FeedTrackingRow.entity,
            FeedTrackingRow.site,
            FeedTrackingRow.target_digest,
            FeedTrackingRow.feed,
        )
        if cursor is not None:
            position = cls.decode(cursor, fingerprint, watermark)
            statement = statement.where(
                tuple_(*key)
                > (position.entity, position.site, position.target_digest, position.feed)
            )
        rows = list(session.execute(statement.order_by(*key).limit(cls.PAGE_SIZE + 1)))
        evidence = [
            FeedEvidence(
                entity=row.entity,
                site=row.site,
                target=row.target,
                feed=row.feed,
                last_completed_run=row.last_completed_run,
                newest_source_time=row.newest_timestamp,
                published_at=published,
            )
            for row, published in rows[: cls.PAGE_SIZE]
        ]
        next_cursor = None
        if len(rows) > cls.PAGE_SIZE:
            last = rows[cls.PAGE_SIZE - 1][0]
            position = FeedCursor(
                fingerprint=fingerprint,
                entity=last.entity,
                watermark=watermark,
                site=last.site,
                target_digest=last.target_digest,
                feed=last.feed,
            )
            next_cursor = (
                base64.urlsafe_b64encode(position.model_dump_json().encode()).decode().rstrip("=")
            )
        return evidence, next_cursor

    @staticmethod
    def decode(token: str, fingerprint: str, watermark: int) -> FeedCursor:
        """Reject malformed, scope-mismatched and stale feed continuations."""
        try:
            if not 1 <= len(token) <= 4096:
                raise ValueError("token size")
            decoded = base64.b64decode(
                token + "=" * (-len(token) % 4), altchars=b"-_", validate=True
            )
            position = FeedCursor.model_validate_json(decoded, strict=True)
            if position.fingerprint != fingerprint:
                raise ValueError("scope mismatch")
        except (ValueError, ValidationError, binascii.Error) as exc:
            raise BrowseError("Invalid feed cursor; restart the analytics view.") from exc
        if position.watermark != watermark:
            raise BrowseError("Data changed while browsing; restart the analytics view.", "stale")
        return position
