"""Manage durable event boundaries and scoped deletion evidence in short transactions."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from collections.abc import Iterable
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.domain.errors import ConfigurationError
from audre.storage.interfaces import DatabaseSessions
from audre.storage.tables import EventEntityRow, EventGapRow, EventStreamRow


class EventStream:
    """Read committed positions and maintain bounded, content-free gap intervals."""

    @staticmethod
    def state(session: Session) -> EventStreamRow:
        """Read the stream in the caller's snapshot, rejecting an uninitialized schema."""
        row = session.get(EventStreamRow, 1, populate_existing=True)
        if row is None:
            raise ConfigurationError("Event stream is not initialized; run audre db status")
        return row

    @classmethod
    def rotate(cls, database: DatabaseSessions) -> str:
        """Invalidate cursors after a restore while retaining event ordering.

        :param database: Restored database with all other clients stopped.
        :return: Newly assigned database generation UUID.
        """
        with database.transaction() as session:
            state = cls.state(session)
            state.generation = str(uuid4())
            state.cursor_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
            return state.generation

    @classmethod
    def record_deletions(cls, session: Session, identifiers: Iterable[int]) -> None:
        """Capture entity attribution before rows and their memberships are deleted."""
        for identifier in identifiers:
            entities = list(
                session.scalars(
                    select(EventEntityRow.entity)
                    .where(EventEntityRow.event_id == identifier)
                    .order_by(EventEntityRow.entity)
                )
            )
            cls.add_gap(session, identifier, identifier, entities)

    @staticmethod
    def add_gap(session: Session, first: int, last: int, entities: list[str]) -> None:
        """Merge touching intervals only when their complete entity scopes agree."""
        entities = sorted(set(entities))
        scope_key = hashlib.sha256(json.dumps(entities).encode()).hexdigest()
        session.flush()
        overlaps = list(
            session.scalars(
                select(EventGapRow).where(
                    EventGapRow.scope_key == scope_key,
                    EventGapRow.first_id <= last + 1,
                    EventGapRow.last_id >= first - 1,
                )
            )
        )
        for row in overlaps:
            if row.entities != entities:
                raise ConfigurationError("Event retention scope digest collision")
            first, last = min(first, row.first_id), max(last, row.last_id)
            session.delete(row)
        session.add(
            EventGapRow(first_id=first, last_id=last, scope_key=scope_key, entities=entities)
        )
