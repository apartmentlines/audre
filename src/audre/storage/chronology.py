"""Share timestamp keyset ordering with null dates last in either direction."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ColumnElement, and_, or_


class Chronology:
    """Apply identical ordering and continuation semantics to current or observed timestamps."""

    @staticmethod
    def after(
        timestamp: ColumnElement[datetime | None] | ColumnElement[datetime],
        identity: ColumnElement[int],
        value: datetime | None,
        last: int,
        descending: bool,
        *,
        inclusive: bool = False,
    ) -> ColumnElement[bool]:
        """Continue across timestamp ties and into the final unknown-date bucket."""
        after_id = identity < last if descending else identity > last
        if inclusive:
            after_id = or_(after_id, identity == last)
        if value is None:
            return and_(timestamp.is_(None), after_id)
        after_time = timestamp < value if descending else timestamp > value
        return or_(timestamp.is_(None), after_time, and_(timestamp == value, after_id))
