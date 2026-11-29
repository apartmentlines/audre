"""Authorize each record, schema and diagnostic request using current account state."""

from __future__ import annotations

from pathlib import Path

from audre.diagnostics.queries import DiagnosticQueries
from audre.domain.contracts import JsonObject
from audre.domain.queries import RecordPage, RecordQuery
from audre.domain.event_queries import EventBatch, EventQuery, StatusQuery
from audre.storage.queries import RecordQueries
from audre.storage.schemas import SchemaQueries
from audre.users.service import AuthorizationDenied, Principal, UserService


class AuthorizedObservation:
    """Expose only observation capabilities; local administration is a separate service."""

    def __init__(self, users: UserService, state_dir: Path | None = None) -> None:
        self.users = users
        self.record_queries = RecordQueries(users.database)
        self.diagnostic_queries = DiagnosticQueries(users.database, state_dir)
        self.schema_queries = SchemaQueries(users.database, users.entities.configuration.config_dir)

    def _scope(self, principal: Principal, requested: list[str]) -> frozenset[str]:
        """Deny explicit unauthorized entity names before accessing schemas or records."""
        allowed = self.users.permissions(principal)
        if set(requested) - allowed:
            raise AuthorizationDenied("Entity access denied")
        return allowed

    def records(self, principal: Principal, request: RecordQuery) -> RecordPage:
        """Reapply grants before matches, counts, pagination and ancestor expansion."""
        return self.record_queries.query(
            request, allowed_entities=self._scope(principal, request.entities)
        )

    def events(self, principal: Principal, request: EventQuery) -> EventBatch:
        """Exclude unscoped events and sanitize mixed-entity information."""
        return self.diagnostic_queries.events(
            request,
            allowed_entities=self._scope(principal, request.entities),
            principal=f"{principal.user_id}:{principal.credential_version}",
        )

    def status(self, principal: Principal, request: StatusQuery) -> list[JsonObject]:
        """Count and summarize only the caller's permitted execution evidence."""
        return self.diagnostic_queries.status(
            request, allowed_entities=self._scope(principal, request.entities)
        )

    def schemas(self, principal: Principal, entities: list[str]) -> list[JsonObject]:
        """Read permitted stored definitions or configured metadata before first collection."""
        allowed = self._scope(principal, entities)
        return self.schema_queries.query(entities, allowed=allowed)
