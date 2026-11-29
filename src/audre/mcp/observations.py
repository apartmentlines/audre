"""Expose four observation operations with per-request account authorization."""

from __future__ import annotations

from uuid import UUID
from collections.abc import Callable

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError

from audre.config.paths import Setup
from audre.diagnostics.queries import DiagnosticQueries
from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError
from audre.domain.queries import RecordPage, RecordQuery
from audre.domain.event_queries import EventBatch, EventQuery, StatusQuery
from audre.storage.database import Database
from audre.storage.queries import RecordQueries
from audre.storage.schemas import SchemaQueries
from audre.users.observation import AuthorizedObservation
from audre.users.service import AuthorizationDenied, Principal, UserService


class ObservationTools:
    """Choose an explicit local boundary or freshly authorized remote queries."""

    def __init__(self, setup: Setup, database: Database, *, no_auth: bool) -> None:
        self.authorized = (
            None
            if no_auth
            else AuthorizedObservation(
                UserService(database, setup.paths.config_dir), setup.paths.state_dir
            )
        )
        self.local_records = RecordQueries(database)
        self.local_diagnostics = DiagnosticQueries(database, setup.paths.state_dir)
        self.local_schemas = SchemaQueries(database, setup.paths.config_dir)

    @staticmethod
    def principal() -> Principal:
        """Require the verified subject and credential generation from MCP auth middleware."""
        token = get_access_token()
        if token is None or token.subject is None or token.claims is None:
            raise AuthorizationDenied("Authentication is required")
        try:
            return Principal(
                user_id=UUID(token.subject), credential_version=token.claims["credential_version"]
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise AuthorizationDenied("Fresh authentication is required") from exc

    def records(self, query: RecordQuery) -> RecordPage:
        """Read published records with filters, stable pagination, and optional ancestor context."""
        if self.authorized is not None:
            return self.invoke(self.authorized.records, self.principal(), query)
        return self.invoke(self.local_records.query, query)

    def schemas(self, entities: list[str]) -> list[JsonObject]:
        """Read entity field definitions; an empty list selects all permitted entities."""
        if self.authorized is not None:
            return self.invoke(self.authorized.schemas, self.principal(), entities)
        return self.invoke(self.local_schemas.query, entities)

    def events(self, query: EventQuery) -> EventBatch:
        """Read already-recorded events, never wait or subscribe. AND across filters, OR within arrays; severity is a minimum. Default latest 50, time bounds select all, tail=0 initializes a resume token. Follow next_cursor to drain a fixed snapshot, then use resume_cursor for later catch-up with identical filters. Page size is 1–500. Tail/cursor/resume are mutually exclusive. Metadata and opaque tokens are authorization-scoped."""
        if self.authorized is not None:
            return self.invoke(self.authorized.events, self.principal(), query)
        return self.invoke(self.local_diagnostics.events, query)

    def status(self, query: StatusQuery) -> list[JsonObject]:
        """Read current scoped run/attempt states without controlling work. Time bounds select run start, outcomes select current state, and page_size limits run summaries. Counts cover authorized retained evidence; notices explain omissions. Event-only filters belong to events. A partially authorized attempt has unknown outcome rather than exposing shared state."""
        if self.authorized is not None:
            return self.invoke(self.authorized.status, self.principal(), query)
        return self.invoke(self.local_diagnostics.status, query)

    @staticmethod
    def invoke[T](operation: Callable[..., T], *args: object) -> T:
        """Expose safe domain rejections as expected tool errors; leave crashes to the SDK."""
        try:
            return operation(*args)
        except AudreError as exc:
            raise ToolError(str(exc)) from exc
