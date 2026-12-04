"""Authorize each record, schema and diagnostic request using current account state."""

from __future__ import annotations

from pathlib import Path

from audre.analytics.observations import AnalyticsObservations, AnalyticsQuery
from audre.analytics.results import AnalyticsDashboard

from audre.diagnostics.queries import DiagnosticQueries
from audre.diagnostics.status import StatusObservations
from audre.diagnostics.evidence import EvidenceObservations
from audre.domain.evidence_queries import EvidenceQuery, EvidenceResult
from audre.domain.contracts import JsonObject
from audre.domain.entity_queries import EntityQuery, EntityResult
from audre.domain.queries import RecordPage, RecordQuery
from audre.domain.event_queries import (
    EventBatch,
    EventQuery,
    StatusPage,
    StatusPageQuery,
)
from audre.domain.target_queries import (
    TargetHistoryQuery,
    TargetHistoryResult,
    TargetQuery,
    TargetResult,
)
from audre.storage.queries import RecordQueries
from audre.storage.collection_observations import CollectionObservations
from audre.storage.schemas import SchemaQueries
from audre.storage.target_observations import TargetObservations
from audre.users.service import AuthorizationDenied, Principal, UserService
from audre.search.contracts import SearchQuery, SearchResult
from audre.search.reader import SearchReader


class AuthorizedObservation:
    """Expose only observation capabilities; local administration is a separate service."""

    def __init__(self, users: UserService, state_dir: Path | None = None) -> None:
        self.users: UserService = users
        self.record_queries: RecordQueries = RecordQueries(users.database)
        self.analytics_queries: AnalyticsObservations = AnalyticsObservations(
            users.database, users.entities.configuration.config_dir
        )
        self.collection_queries: CollectionObservations = CollectionObservations(
            users.database, users.entities.configuration.config_dir
        )
        self.diagnostic_queries: DiagnosticQueries = DiagnosticQueries(users.database, state_dir)
        self.status_queries: StatusObservations = StatusObservations(users.database, state_dir)
        self.evidence_queries: EvidenceObservations | None = (
            EvidenceObservations(users.database, state_dir) if state_dir else None
        )
        self.schema_queries: SchemaQueries = SchemaQueries(
            users.database, users.entities.configuration.config_dir
        )
        self.target_queries: TargetObservations = TargetObservations(
            users.database, users.entities.configuration.config_dir
        )

    def _scope(self, principal: Principal, requested: list[str]) -> frozenset[str]:
        """Deny explicit unauthorized entity names before accessing schemas or records."""
        allowed = self.users.permissions(principal)
        if set(requested) - allowed:
            raise AuthorizationDenied("Entity access denied")
        return allowed

    def records(self, principal: Principal, request: RecordQuery) -> RecordPage:
        """Reapply grants before matches, counts, pagination and ancestor expansion."""
        return self.record_queries.query(
            request,
            allowed_entities=self._scope(
                principal,
                request.entities
                + [target.entity for target in request.targets]
                + ([request.thread.entity] if request.thread else []),
            ),
            principal=f"{principal.user_id}:{principal.credential_version}",
        )

    def search(
        self, principal: Principal, request: SearchQuery, reader: SearchReader
    ) -> SearchResult:
        """Apply current grants before relevance counts and reject revocation during backend I/O."""
        allowed = self._scope(
            principal, request.entities + [target.entity for target in request.targets]
        )
        return reader.query(
            request, allowed_entities=allowed, reauthorize=lambda: self.users.permissions(principal)
        )

    def targets(self, principal: Principal, request: TargetQuery) -> TargetResult:
        """Authorize discovery and exact lookup before accessing target data."""
        return self.target_queries.targets(
            request,
            allowed_entities=self._scope(principal, [request.entity]),
            principal=f"{principal.user_id}:{principal.credential_version}",
        )

    def entities(self, principal: Principal, request: EntityQuery) -> EntityResult:
        """Discover or inspect only currently permitted entity namespaces."""
        return self.collection_queries.entities(
            request,
            allowed_entities=self._scope(principal, [request.entity] if request.entity else []),
            principal=f"{principal.user_id}:{principal.credential_version}",
        )

    def analytics(self, principal: Principal, request: AnalyticsQuery) -> AnalyticsDashboard:
        """Check current grants before any aggregation or feed continuation."""
        return self.analytics_queries.query(
            request,
            allowed_entities=self._scope(principal, [request.entity]),
            principal=f"{principal.user_id}:{principal.credential_version}",
        )

    def target_history(
        self, principal: Principal, request: TargetHistoryQuery
    ) -> TargetHistoryResult:
        """Reauthorize every membership page using current account state."""
        return self.target_queries.history(
            request,
            allowed_entities=self._scope(principal, [request.entity]),
            principal=f"{principal.user_id}:{principal.credential_version}",
        )

    def events(self, principal: Principal, request: EventQuery) -> EventBatch:
        """Exclude unscoped events and sanitize mixed-entity information."""
        return self.diagnostic_queries.events(
            request,
            allowed_entities=self._scope(
                principal, request.entities + [item.entity for item in request.targets]
            ),
            principal=f"{principal.user_id}:{principal.credential_version}",
        )

    def status(self, principal: Principal, request: StatusPageQuery) -> StatusPage:
        """Reauthorize paged runs and attempts before reading execution details."""
        return self.status_queries.query(
            request,
            allowed_entities=self._scope(
                principal, request.entities + [item.entity for item in request.targets]
            ),
            principal=f"{principal.user_id}:{principal.credential_version}",
        )

    def schemas(self, principal: Principal, entities: list[str]) -> list[JsonObject]:
        """Read permitted stored definitions or configured metadata before first collection."""
        allowed = self._scope(principal, entities)
        return self.schema_queries.query(entities, allowed=allowed)

    def evidence(self, principal: Principal, request: EvidenceQuery) -> EvidenceResult:
        """Reauthorize stored evidence on every read, including changed grants and credentials."""
        allowed = self._scope(principal, [])
        if self.evidence_queries is None:
            return EvidenceResult(artifact_id=request.artifact_id, availability="unavailable")
        return self.evidence_queries.query(request, allowed_entities=allowed)
