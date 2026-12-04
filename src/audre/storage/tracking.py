"""Read verified source coverage and reconcile proposals inside publication transactions."""

from __future__ import annotations

from collections.abc import Sequence
import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.domain.errors import AudreError
from audre.domain.retrieval import (
    CollectionCompletion,
    CollectionScope,
    FeedCompletion,
    FeedTracking,
)
from audre.storage.database import Database
from audre.storage.tables import FeedTrackingRow


class CollectionTracking:
    """Keep database sessions out of browsing and leave commit authority to the publisher."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    @staticmethod
    def digest(target: str) -> str:
        """Index canonical URLs portably without discarding their collision-checking text."""
        return hashlib.sha256(target.encode()).hexdigest()

    def read(self, scope: CollectionScope) -> dict[str, FeedTracking]:
        """Return a detached snapshot; absent coverage stays absent even if records exist."""
        feeds = self.builtin_feeds(scope.site) or ()
        result = {name: FeedTracking() for name in feeds}
        with self.database.read() as session:
            rows = session.scalars(
                select(FeedTrackingRow).where(
                    FeedTrackingRow.entity == scope.entity,
                    FeedTrackingRow.site == scope.site,
                    FeedTrackingRow.target_digest == self.digest(scope.target),
                )
            )
            for row in rows:
                if row.target != scope.target:
                    raise AudreError("Feed target digest collision")
                allowed = self.builtin_feeds(scope.site)
                if allowed is not None and row.feed not in allowed:
                    raise AudreError("Stored feed is not supported by its site")
                result[row.feed] = FeedTracking(
                    newest_timestamp=row.newest_timestamp,
                    last_completed_run=row.last_completed_run,
                    publication_id=row.publication_id,
                )
        return result

    def snapshot(
        self, entities: Sequence[str], sites: Sequence[str]
    ) -> dict[tuple[str, str, str], dict[str, FeedTracking]]:
        """Copy declared entity/site coverage before browsing, including source-resolved target aliases."""
        result: dict[tuple[str, str, str], dict[str, FeedTracking]] = {}
        with self.database.read() as session:
            rows = session.scalars(
                select(FeedTrackingRow).where(
                    FeedTrackingRow.entity.in_(entities),
                    FeedTrackingRow.site.in_(sites),
                )
            )
            for row in rows:
                if row.target_digest != self.digest(row.target):
                    raise AudreError("Stored collection tracking scope is invalid")
                scope = CollectionScope(
                    entity=row.entity,
                    site=row.site,
                    target=row.target,
                )
                allowed = self.builtin_feeds(scope.site)
                if allowed is not None and row.feed not in allowed:
                    raise AudreError("Stored feed is not supported by its site")
                feeds = result.setdefault((scope.entity, scope.site, scope.target), {})
                feeds[row.feed] = FeedTracking(
                    newest_timestamp=row.newest_timestamp,
                    last_completed_run=row.last_completed_run,
                    publication_id=row.publication_id,
                )
        return result

    @staticmethod
    def builtin_feeds(site: str) -> tuple[str, ...] | None:
        """Keep required discussion feeds explicit; other sites name their own feeds."""
        return {"reddit": ("posts", "comments"), "facebook": ("posts",)}.get(site)

    def reconcile(
        self, session: Session, completions: Sequence[CollectionCompletion], publication_id: int
    ) -> None:
        """Apply verified proposals under the caller's publication ownership and transaction."""
        for completion in completions:
            scope = completion.scope
            for evidence in completion.passes:
                if not isinstance(evidence, FeedCompletion):
                    continue
                key = scope.entity, scope.site, self.digest(scope.target), evidence.pass_name
                row = session.get(FeedTrackingRow, key)
                if row is not None:
                    if row.target != scope.target:
                        raise AudreError("Feed target digest collision")
                    if completion.run_start < row.last_completed_run:
                        continue
                else:
                    row = FeedTrackingRow(
                        entity=scope.entity,
                        site=scope.site,
                        target_digest=key[2],
                        feed=evidence.pass_name,
                        target=scope.target,
                    )
                    session.add(row)
                candidate = evidence.newest_timestamp
                if candidate is not None and (
                    row.newest_timestamp is None or candidate > row.newest_timestamp
                ):
                    row.newest_timestamp = candidate
                row.last_completed_run = completion.run_start
                row.publication_id = publication_id
