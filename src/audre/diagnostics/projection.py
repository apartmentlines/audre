"""Project event rows through entity authorization before returning content or artifacts."""

from __future__ import annotations

from pathlib import Path

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from audre.domain.contracts import JsonObject
from audre.storage.tables import ArtifactRow, EventEntityRow, EventRow


class EventProjection:
    """Hide shared context and retain only permitted entity-specific metadata."""

    def __init__(self, artifact_root: Path | None = None) -> None:
        self.artifact_root: Path | None = artifact_root

    def event(self, session: Session, row: EventRow, allowed: frozenset[str] | None) -> JsonObject:
        """Return safe event fields; cursors do not alter these authorization checks."""
        scopes = list(
            session.scalars(
                select(EventEntityRow)
                .where(EventEntityRow.event_id == row.id)
                .order_by(EventEntityRow.entity)
            )
        )
        mixed = allowed is not None and any(scope.entity not in allowed for scope in scopes)
        selected = [scope for scope in scopes if allowed is None or scope.entity in allowed]
        artifacts: list[JsonValue] = (
            []
            if mixed
            else [
                self.artifact(artifact)
                for artifact in session.scalars(
                    select(ArtifactRow)
                    .where(ArtifactRow.event_id == row.id)
                    .order_by(ArtifactRow.id)
                )
            ]
        )
        return {
            "id": row.id,
            "occurred_at": row.occurred_at.isoformat(),
            "run_id": row.run_id,
            "attempt_id": row.attempt_id,
            "profile": None if mixed else row.profile,
            "plan": None if mixed else row.plan,
            "site": None if mixed else row.site,
            "step": None if mixed else row.step,
            "severity": row.severity,
            "category": row.category,
            "outcome": row.outcome,
            "operation": "event.scoped" if mixed else row.operation,
            "message": "Details restricted to permitted entities" if mixed else row.message,
            "details": {} if mixed else row.details,
            "entities": [scope.entity for scope in selected],
            "entity_details": {scope.entity: scope.details for scope in selected},
            "retry_number": row.retry_number,
            "next_retry_at": row.next_retry_at.isoformat() if row.next_retry_at else None,
            "artifacts": artifacts,
            "restricted_details": mixed,
        }

    def artifact(self, row: ArtifactRow) -> JsonObject:
        """Report managed evidence availability without revealing filesystem paths."""
        availability = row.availability
        if availability == "available":
            path = (
                (self.artifact_root / row.relative_path).resolve() if self.artifact_root else None
            )
            if (
                path is None
                or self.artifact_root is None
                or not path.is_relative_to(self.artifact_root)
                or not path.is_file()
            ):
                availability = "unavailable"
        return {"id": row.id, "kind": row.kind, "availability": availability, "active": row.active}
