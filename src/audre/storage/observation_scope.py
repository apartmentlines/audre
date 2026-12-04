"""Share authorization, target resolution and continuation boundaries for read tools."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from audre.domain.contracts import Contract
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.target_queries import TargetIdentity
from audre.storage.cursors import Cursor, CursorCodec
from audre.storage.database import Database
from audre.storage.tables import PublicationRow
from audre.storage.target_queries import TargetQueries


class ObservationScope:
    """Require authorization before resolving identities or querying scoped evidence."""

    def __init__(
        self,
        database: Database,
        allowed: frozenset[str] | None = None,
        principal: str = "trusted-local",
    ) -> None:
        self.database: Database = database
        self.allowed: frozenset[str] | None = allowed
        self.principal: str = principal

    def require(self, entities: Iterable[str]) -> None:
        """Reject explicit hidden entities without probing their existence."""
        if self.allowed is not None and set(entities) - self.allowed:
            raise ConfigurationError("Entity access denied")

    def targets(self, session: Session, identities: list[TargetIdentity]) -> list[TargetIdentity]:
        """Resolve aliases only within each authorized entity namespace."""
        self.require(identity.entity for identity in identities)
        return [
            TargetIdentity(entity=entity, target=TargetQueries.resolve(session, entity, target))
            for entity, target in sorted({(item.entity, item.target) for item in identities})
        ]

    def boundary(
        self,
        session: Session,
        request: Contract,
        kind: str,
        token: str | None,
        *,
        controls: set[str] | None = None,
    ) -> Cursor:
        """Bind stateless positions to installation, selection, account and current grants."""
        filters = request.model_dump(
            mode="json",
            exclude=controls or {"cursor", "page_size", "max_response_bytes"},
        )
        filters.update(database=self.database.cursor_identity(), principal=self.principal)
        fingerprint = CursorCodec.fingerprint(filters, self.allowed)
        maximum = session.scalar(select(func.max(PublicationRow.id))) or 0
        return (
            CursorCodec.decode(token, kind, fingerprint, maximum)
            if token is not None
            else Cursor(kind=kind, fingerprint=fingerprint, horizon=maximum, last=0)
        )

    @staticmethod
    def bounded[T: Contract](result: T, maximum: int) -> T:
        """Reject oversized complete results without silently losing evidence."""
        if len(result.model_dump_json().encode()) > maximum:
            raise AudreError(
                "Complete response exceeds byte limit; reduce page_size or increase max_response_bytes"
            )
        return result
