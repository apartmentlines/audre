"""Resolve batched comment roots in SQL without materializing ancestor payloads."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, aliased

from audre.domain.browse import BrowseError
from audre.storage.tables import RecordRow


class DiscussionRoots:
    """Follow verified full-identity parent chains and explicit unavailable-root evidence."""

    @staticmethod
    def resolve(session: Session, rows: Sequence[RecordRow]) -> dict[int, int | None]:
        """Return at most one known structural root per input, using one recursive batch query.

        UNION deduplicates ancestor pairs, so cycles terminate in SQL and are reported
        as missing terminal boundaries. Only integer IDs survive the query. Explicit
        root evidence never crosses entity or target boundaries.
        """
        if not rows:
            return {}
        if len(rows) > 300:
            raise ValueError("relationship batch exceeds 300 records")
        child, parent = aliased(RecordRow), aliased(RecordRow)
        ancestors = (
            select(RecordRow.id.label("origin"), RecordRow.id.label("current"))
            .where(RecordRow.id.in_([row.id for row in rows]))
            .cte("analytics_ancestors", recursive=True)
        )
        ancestors = ancestors.union(
            select(ancestors.c.origin, parent.id)
            .join(child, child.id == ancestors.c.current)
            .join(
                parent,
                and_(
                    parent.id == child.parent_id,
                    parent.entity == child.entity,
                    parent.target == child.target,
                    parent.source_identity == child.source_parent_identity,
                ),
            )
        )
        entry, terminal, explicit = aliased(RecordRow), aliased(RecordRow), aliased(RecordRow)
        root_identity = func.coalesce(terminal.source_root_identity, entry.source_root_identity)
        root_id = case((terminal.source_parent_identity.is_(None), terminal.id), else_=explicit.id)
        resolved_identity = case(
            (terminal.source_parent_identity.is_(None), terminal.source_identity),
            else_=explicit.source_identity,
        )
        query = (
            select(ancestors.c.origin, root_id, resolved_identity)
            .join(entry, entry.id == ancestors.c.origin)
            .join(terminal, terminal.id == ancestors.c.current)
            .outerjoin(
                explicit,
                and_(
                    explicit.entity == entry.entity,
                    explicit.target == entry.target,
                    explicit.source_identity == root_identity,
                    explicit.parent_id.is_(None),
                    explicit.source_parent_identity.is_(None),
                ),
            )
            .where(terminal.parent_id.is_(None))
        )
        values = {origin: (root, identity) for origin, root, identity in session.execute(query)}
        if set(values) != {row.id for row in rows}:
            raise BrowseError(
                "Discussion relationships contain a cycle or invalid parent link.", "corrupt"
            )
        identities = {row.id: row.source_root_identity for row in rows}
        if any(
            identities[key] is not None and identity is not None and identities[key] != identity
            for key, (_, identity) in values.items()
        ):
            raise BrowseError(
                "Discussion relationships contain contradictory root identities.", "corrupt"
            )
        inconsistent = session.scalar(
            select(ancestors.c.origin)
            .join(child, child.id == ancestors.c.current)
            .outerjoin(parent, parent.id == child.parent_id)
            .where(
                child.parent_id.is_not(None),
                or_(
                    parent.id.is_(None),
                    parent.entity != child.entity,
                    parent.target != child.target,
                    parent.source_identity != child.source_parent_identity,
                ),
            )
            .limit(1)
        )
        if inconsistent is not None:
            raise BrowseError("Discussion relationships contain an invalid parent link.", "corrupt")
        return {key: value[0] for key, value in values.items()}
