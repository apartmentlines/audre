"""Read relevance matches while enforcing authoritative scope, freshness and context bounds."""

from __future__ import annotations

import json
from collections.abc import Callable

from meilisearch import Client
from meilisearch.errors import MeilisearchApiError
from sqlalchemy import func, select

from audre.domain.errors import AudreError
from audre.domain.queries import QueryRecord, RecordPage
from audre.domain.target_queries import TargetIdentity
from audre.search.backend import SearchBackend, SearchUnavailable
from audre.search.contracts import SearchHit, SearchQuery, SearchResult
from audre.search.projection import SearchProjection
from audre.storage.database import Database
from audre.storage.observation_scope import ObservationScope
from audre.storage.queries import RecordQueries
from audre.storage.tables import PublicationRow, RecordRow, SearchIndexRow, SearchRecordRow


class SearchReader:
    """Hydrate current records; never trust indexed payloads as response content."""

    def __init__(self, database: Database, backend: SearchBackend) -> None:
        self.database: Database = database
        self.backend: SearchBackend = backend

    @staticmethod
    def quote(value: str) -> str:
        """Encode filter literals rather than interpolating user syntax into expressions."""
        return json.dumps(value, ensure_ascii=False)

    def query(
        self,
        request: SearchQuery,
        *,
        allowed_entities: frozenset[str] | None = None,
        reauthorize: Callable[[], frozenset[str]] | None = None,
    ) -> SearchResult:
        """Apply grants before remote pagination, then validate current source and permissions."""
        scope = ObservationScope(self.database, allowed_entities)
        scope.require([*request.entities, *(item.entity for item in request.targets)])
        if not self.backend.enabled:
            return SearchResult(availability="disabled", notices=["Search integration is disabled"])
        if allowed_entities == frozenset():
            return SearchResult(availability="available", estimated_total=0)
        with self.database.read() as session:
            identity = session.get(SearchIndexRow, 1)
            if identity is None:
                return SearchResult(
                    availability="not_indexed",
                    notices=["Check audre db status before running audre search sync"],
                )
            uid = identity.uid
            targets = scope.targets(session, request.targets)
        filters = self.filters(request, allowed_entities, targets)

        def search(client: Client) -> dict[str, object] | None:
            """Distinguish a reachable server without this index from empty results."""
            try:
                return client.index(uid).search(
                    request.text,
                    {
                        "filter": " AND ".join(filters),
                        "offset": request.offset,
                        "limit": request.page_size,
                        "attributesToRetrieve": ["id", "entity", "fingerprint"],
                    },
                )
            except MeilisearchApiError as exc:
                if exc.code == "index_not_found":
                    return None
                raise

        try:
            response = self.backend.call(search)
        except SearchUnavailable as exc:
            return SearchResult(availability="unavailable", notices=[str(exc)])
        if reauthorize is not None and reauthorize() != allowed_entities:
            raise AudreError("Permissions changed; restart search")
        if response is None:
            return SearchResult(
                availability="not_indexed", notices=["Run audre search sync to create the index"]
            )
        hits = response.get("hits")
        if not isinstance(hits, list):
            raise AudreError("Invalid search response")
        ranked, records, incomplete = self.hydrate(request, hits, allowed_entities)

        notices = [
            "Relevance order is live; totals are estimates and pages may change during indexing."
        ]
        if incomplete:
            notices.append("Some current records are not indexed. Run audre search sync.")
        if len(ranked) != len(hits):
            notices.append(
                "Outdated or deleted hits were omitted; run audre search sync. This page may be short."
            )
        estimated = response.get("estimatedTotalHits")
        next_offset = request.offset + len(hits)
        result = SearchResult(
            availability="available",
            hits=ranked,
            records=records,
            estimated_total=estimated if isinstance(estimated, int) else None,
            next_offset=(
                next_offset
                if len(hits) == request.page_size
                and (not isinstance(estimated, int) or next_offset < estimated)
                else None
            ),
            notices=notices,
        )
        if reauthorize is not None and reauthorize() != allowed_entities:
            raise AudreError("Permissions changed; restart search")
        return ObservationScope.bounded(result, request.max_response_bytes)

    def filters(
        self,
        request: SearchQuery,
        allowed_entities: frozenset[str] | None,
        targets: list[TargetIdentity],
    ) -> list[str]:
        """Build typed, escaped filters before the engine applies ranking and counts."""
        filters: list[str] = []
        for field, values in (
            ("entity", sorted(allowed_entities) if allowed_entities is not None else []),
            ("entity", request.entities),
            ("kind", request.kinds),
        ):
            if values:
                filters.append(f"{field} IN [{', '.join(self.quote(value) for value in values)}]")
        if targets:
            filters.append(
                "("
                + " OR ".join(
                    f"(entity = {self.quote(item.entity)} AND target = {self.quote(item.target)})"
                    for item in targets
                )
                + ")"
            )
        if request.since is not None:
            filters.append(f"{request.time_field} >= {request.since.timestamp()}")
        if request.until is not None:
            filters.append(f"{request.time_field} < {request.until.timestamp()}")

        return filters

    def hydrate(
        self, request: SearchQuery, hits: list[object], allowed_entities: frozenset[str] | None
    ) -> tuple[list[SearchHit], RecordPage | None, bool]:
        """Validate matched fingerprints and construct bounded context in one database snapshot."""
        with self.database.read() as session:
            identifiers = [
                int(str(hit["id"]))
                for hit in hits
                if isinstance(hit, dict) and str(hit.get("id", "")).isdecimal()
            ]
            statement = select(RecordRow).where(RecordRow.id.in_(identifiers))
            if allowed_entities is not None:
                statement = statement.where(RecordRow.entity.in_(allowed_entities))
            rows = {row.id: row for row in session.scalars(statement)}
            metadata = SearchProjection.targets(session, rows.values())
            matched: dict[int, RecordRow] = {}
            ranked: list[SearchHit] = []
            for hit in hits:
                if not isinstance(hit, dict) or not str(hit.get("id", "")).isdecimal():
                    continue
                row = rows.get(int(str(hit["id"])))
                if row is None:
                    continue
                document = SearchProjection.document(row, metadata.get((row.entity, row.target)))
                if (
                    hit.get("fingerprint") != document["fingerprint"]
                    or hit.get("entity") != row.entity
                ):
                    continue
                matched[row.id] = row
                ranked.append(
                    SearchHit(
                        record_id=row.id,
                        entity=row.entity,
                        target=row.target,
                        kind=str(document["kind"]),
                        title=str(document["title"])[:300],
                        excerpt=SearchProjection.excerpt(row.payload, request.text),
                    )
                )
            records = None
            if matched:
                queries = RecordQueries(self.database)
                context = dict(matched)
                if request.mode == "new_in_context":
                    queries.ancestors(
                        session, context, request.max_response_records, allowed_entities
                    )
                if len(context) > request.max_response_records:
                    raise AudreError("Complete search context exceeds max_response_records")
                ordered = (
                    queries.ordered(context)
                    if request.mode == "new_in_context"
                    else list(matched.values())
                )
                records = RecordPage(
                    records=[
                        QueryRecord(record=queries.record(session, row), is_match=row.id in matched)
                        for row in ordered
                    ],
                    schemas=queries.schemas(session, ordered),
                    target_metadata=queries.targets(session, ordered),
                    total_matches=len(matched),
                    snapshot_publication=session.scalar(select(func.max(PublicationRow.id))) or 0,
                    next_cursor=None,
                    next_after_publication=None,
                )
            pending = (
                select(func.count())
                .select_from(RecordRow)
                .outerjoin(SearchRecordRow, SearchRecordRow.record_id == RecordRow.id)
                .where(
                    (SearchRecordRow.confirmed.is_(None))
                    | (SearchRecordRow.confirmed != SearchRecordRow.desired)
                )
            )
            if allowed_entities is not None:
                pending = pending.where(RecordRow.entity.in_(allowed_entities))
            incomplete = bool(session.scalar(pending))
        return ranked, records, incomplete
