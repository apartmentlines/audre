"""Resolve target-scoped thread membership without loading whole discussions."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib

from sqlalchemy import CTE, or_, select
from sqlalchemy.orm import Session

from audre.domain.browse import BrowseError, BrowseRequest
from audre.storage.browse_ancestry import BrowseAncestry
from audre.storage.tables import RecordRow


@dataclass(frozen=True)
class ThreadSelection:
    """Keep one accessible root/boundary and a database-side set of member IDs."""

    anchor: RecordRow
    members: CTE
    unavailable_root: bool


class BrowseThreads:
    """Use full source identities and verified parent chains within one target."""

    @staticmethod
    def resolve(session: Session, request: BrowseRequest, limit: int) -> ThreadSelection:
        """Find an accessible root and include explicit-root fragments and generic descendants."""
        statement = select(RecordRow).where(
            RecordRow.id == request.thread_id, RecordRow.entity == request.entity
        )
        if request.target is not None:
            statement = statement.where(RecordRow.target == request.target)
        entry = session.scalar(statement)
        if entry is None:
            raise BrowseError("Thread not found in this entity or target.", "missing")
        ancestors = BrowseAncestry.expand(session, [entry], limit)
        top = ancestors[BrowseAncestry.roots(ancestors)[entry.id]]
        identity = top.source_root_identity or top.source_identity
        anchor = top
        if top.source_parent_identity is not None and top.source_root_identity is not None:
            root = session.scalar(
                select(RecordRow).where(
                    RecordRow.entity == entry.entity,
                    RecordRow.target == entry.target,
                    RecordRow.identity_digest == hashlib.sha256(identity.encode()).hexdigest(),
                    RecordRow.source_identity == identity,
                )
            )
            if root is not None:
                if root.source_parent_identity is not None or root.parent_id is not None:
                    raise BrowseError("Explicit thread root is not a root record.", "corrupt")
                anchor = root
        members = (
            select(RecordRow.id)
            .where(
                RecordRow.entity == entry.entity,
                RecordRow.target == entry.target,
                or_(RecordRow.id == anchor.id, RecordRow.source_root_identity == identity),
            )
            .cte("thread_members", recursive=True)
        )
        members = members.union(
            select(RecordRow.id)
            .join(members, RecordRow.parent_id == members.c.id)
            .where(
                RecordRow.entity == entry.entity,
                RecordRow.target == entry.target,
            )
        )
        return ThreadSelection(
            anchor=anchor,
            members=members,
            unavailable_root=anchor.source_parent_identity is not None,
        )
