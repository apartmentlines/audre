"""Expand bounded ancestor chains and order nested match pages iteratively."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from audre.domain.browse import BrowseError
from audre.domain.contracts import Contract
from audre.storage.tables import RecordRow


class TreePosition(Contract):
    """Describe structural context without inventing a parent for an unavailable boundary."""

    record_id: int
    depth: int
    group_id: int
    boundary: str | None = None


class BrowseAncestry:
    """Bound SQL expansion and Python traversal without recursive rendering."""

    BATCH_SIZE: int = 300

    @classmethod
    def expand(
        cls, session: Session, matches: Sequence[RecordRow], limit: int
    ) -> dict[int, RecordRow]:
        """Load complete ancestor context, failing explicitly rather than truncating chains."""
        rows = {row.id: row for row in matches}
        while True:
            if len(rows) > limit:
                raise BrowseError(
                    "Complete ancestor context exceeds the limit; use a smaller page or inspect the record directly.",
                    "limit",
                    matches[0].id if matches else None,
                )
            missing = sorted(
                {
                    row.parent_id
                    for row in rows.values()
                    if row.parent_id is not None and row.parent_id not in rows
                }
            )
            if not missing:
                break
            selected = missing[: cls.BATCH_SIZE]
            ancestors = list(
                session.scalars(
                    select(RecordRow)
                    .where(RecordRow.id.in_(selected))
                    .limit(limit - len(rows) + 1)
                    .where(
                        tuple_(RecordRow.entity, RecordRow.target).in_(
                            {(row.entity, row.target) for row in matches}
                        )
                    )
                )
            )
            if len(ancestors) + len(rows) > limit:
                raise BrowseError(
                    "Complete ancestor context exceeds the limit; use a smaller page or inspect the record directly.",
                    "limit",
                    matches[0].id if matches else None,
                )
            if len(ancestors) != len(selected):
                raise BrowseError("Stored ancestry has a missing parent record.", "corrupt")
            rows.update((row.id, row) for row in ancestors)
        cls.roots(rows)
        return rows

    @staticmethod
    def roots(rows: dict[int, RecordRow]) -> dict[int, int]:
        """Verify full identities, entity/target scope, explicit roots and acyclic parents."""
        roots: dict[int, int] = {}
        for start in rows.values():
            current = start
            trail: list[int] = []
            visited: set[int] = set()
            while current.id not in roots:
                if current.id in visited:
                    raise BrowseError("Stored ancestry contains a cycle.", "corrupt")
                visited.add(current.id)
                trail.append(current.id)
                if current.parent_id is None:
                    root_id = current.id
                    break
                parent = rows.get(current.parent_id)
                if (
                    parent is None
                    or parent.entity != current.entity
                    or parent.target != current.target
                ):
                    raise BrowseError(
                        "Stored ancestry crosses a scope or has a missing parent.", "corrupt"
                    )
                if parent.source_identity != current.source_parent_identity:
                    raise BrowseError(
                        "Stored ancestry contradicts source parent identity.", "corrupt"
                    )
                current = parent
            else:
                root_id = roots[current.id]
            for record_id in trail:
                roots[record_id] = root_id
        for row in rows.values():
            top = rows[roots[row.id]]
            expected = (
                top.source_root_identity
                if top.source_parent_identity is not None
                else top.source_identity
            )
            if (
                row.source_root_identity is not None
                and expected is not None
                and row.source_root_identity != expected
            ):
                raise BrowseError("Stored ancestry contradicts source root identity.", "corrupt")
        return roots

    @staticmethod
    def chronological(
        rows: Sequence[RecordRow],
        timestamp: Callable[[RecordRow], datetime | None],
        descending: bool,
    ) -> list[RecordRow]:
        """Match SQL timestamp/ID ordering while placing unknown dates last either way."""
        dated = [row for row in rows if timestamp(row) is not None]
        unknown = [row for row in rows if timestamp(row) is None]
        return sorted(dated, key=lambda row: (timestamp(row), row.id), reverse=descending) + sorted(
            unknown, key=lambda row: row.id, reverse=descending
        )

    @classmethod
    def arrange(
        cls,
        rows: dict[int, RecordRow],
        matches: Sequence[RecordRow],
        timestamp: Callable[[RecordRow], datetime | None],
        descending: bool,
    ) -> list[TreePosition]:
        """Order groups by matching activity and siblings by time, always parent before child."""
        roots = cls.roots(rows)
        children: dict[int, list[RecordRow]] = defaultdict(list)
        groups: dict[tuple[str, str, str], list[RecordRow]] = defaultdict(list)
        group_for: dict[int, tuple[str, str, str]] = {}
        for row in rows.values():
            top = rows[roots[row.id]]
            key = top.entity, top.target, top.source_root_identity or top.source_identity
            group_for[row.id] = key
            if row.parent_id is None:
                groups[key].append(row)
            else:
                children[row.parent_id].append(row)
        ranks: dict[tuple[str, str, str], int] = {}
        for rank, row in enumerate(cls.chronological(matches, timestamp, descending)):
            ranks.setdefault(group_for[row.id], rank)
        result: list[TreePosition] = []
        for key in sorted(groups, key=lambda key: (ranks.get(key, len(matches)), key)):
            group_id = min(row.id for row in groups[key])
            tops = cls.chronological(groups[key], timestamp, descending)
            tops.sort(key=lambda row: row.source_parent_identity is not None)
            pending = [(row, 0) for row in reversed(tops)]
            while pending:
                row, depth = pending.pop()
                boundary = (
                    "Unavailable parent/root; direct parent relationship is not collected."
                    if row.parent_id is None and row.source_parent_identity is not None
                    else None
                )
                result.append(
                    TreePosition(
                        record_id=row.id, depth=depth, group_id=group_id, boundary=boundary
                    )
                )
                pending.extend(
                    (child, depth + 1)
                    for child in reversed(
                        cls.chronological(children[row.id], timestamp, descending)
                    )
                )
        if len(result) != len(rows):
            raise BrowseError("Stored ancestry cannot be displayed completely.", "corrupt")
        return result
