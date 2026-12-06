"""Compose optional search readers, indexing and concise operational status."""

from __future__ import annotations

from meilisearch import Client
from meilisearch.errors import MeilisearchApiError
from sqlalchemy import and_, case, func, select

from audre.config.credentials import CredentialResolver, Credentials
from audre.config.paths import Setup
from audre.domain.contracts import JsonObject
from audre.search.backend import SearchBackend, SearchUnavailable
from audre.search.projection import SearchProjection
from audre.search.reader import SearchReader
from audre.search.writer import SearchWriter
from audre.storage.database import Database
from audre.storage.tables import RecordRow, SearchIndexRow, SearchRecordRow


class SearchService:
    """Share optional backend state for one collection run or server lifetime."""

    def __init__(
        self, setup: Setup, database: Database, credentials: Credentials | None = None
    ) -> None:
        self.database: Database = database
        self.backend: SearchBackend = SearchBackend(
            setup.settings.meilisearch,
            (
                credentials
                if credentials is not None
                else CredentialResolver().resolve(setup.paths.config_dir)
            ),
        )
        self.reader: SearchReader = SearchReader(database, self.backend)
        self.writer: SearchWriter = SearchWriter(database, self.backend)

    def status(self) -> JsonObject:
        """Label local confirmations separately from current server statistics; unknown is null."""
        counts: dict[str, int] = {
            name: 0 for name in ("current", "indexed", "missing", "stale", "pending", "failed")
        }
        with self.database.read() as session:
            index = session.get(SearchIndexRow, 1)
            submitted = index.submitted if index and index.task_id is not None else {}
            category = case(
                (RecordRow.id.in_([int(identifier) for identifier in submitted]), "pending"),
                (SearchRecordRow.failure != "", "failed"),
                (SearchRecordRow.confirmed.is_(None), "missing"),
                (
                    and_(
                        SearchRecordRow.confirmed == SearchRecordRow.desired,
                        SearchRecordRow.projection_version == SearchProjection.VERSION,
                    ),
                    "indexed",
                ),
                else_="stale",
            ).label("category")
            for name, count in session.execute(
                select(category, func.count())
                .select_from(RecordRow)
                .outerjoin(SearchRecordRow, SearchRecordRow.record_id == RecordRow.id)
                .group_by(category)
            ):
                counts[name] = count
                counts["current"] += count
            deletions = (
                session.scalar(
                    select(func.count())
                    .select_from(SearchRecordRow)
                    .where(SearchRecordRow.desired.is_(None))
                )
                or 0
            )
            failures: list[JsonObject] = [
                {"record_id": row.record_id, "reason": row.failure}
                for row in session.scalars(
                    select(SearchRecordRow)
                    .where(SearchRecordRow.failure.is_not(None))
                    .order_by(SearchRecordRow.record_id)
                    .limit(20)
                )
            ]
        uid = self.writer.identity()

        def stats(client: Client) -> JsonObject:
            """Read only the installation's own remote index statistics."""
            try:
                result = client.index(uid).get_stats()
                return {
                    "index_exists": True,
                    "documents": result.number_of_documents,
                    "is_indexing": result.is_indexing,
                }
            except MeilisearchApiError as exc:
                if exc.code == "index_not_found":
                    return {"index_exists": False, "documents": 0, "is_indexing": False}
                raise

        remote = None
        availability = "disabled"
        if self.backend.enabled:
            try:
                remote = self.backend.call(stats)
                availability = "available"
            except SearchUnavailable:
                availability = "unavailable"
        return {
            "availability": availability,
            "local_confirmations": dict(counts),
            "pending_deletions": deletions,
            "remote": remote,
            "failure_examples": [value for value in failures],
            "message": "Local confirmations are not live remote verification; run audre search sync to reconcile",
        }
