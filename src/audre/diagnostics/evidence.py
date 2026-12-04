"""Read existing managed evidence after reauthorizing its complete ownership context."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import os
from pathlib import Path
import stat

from sqlalchemy import select, union
from sqlalchemy.orm import Session

from audre.diagnostics.redaction import SecretRedactor
from audre.domain.evidence_queries import EvidenceQuery, EvidenceResult
from audre.storage.database import Database
from audre.storage.tables import ArtifactRow, AttemptEntityRow, AttemptRow, EventEntityRow, EventRow


class EvidenceObservations:
    """Perform no captures, exports, maintenance or database writes."""

    CAPTURE_LIMIT: int = 16_777_216

    def __init__(self, database: Database, state_dir: Path) -> None:
        self.database: Database = database
        self.root: Path = state_dir.resolve() / "diagnostics" / "artifacts"

    @staticmethod
    def authorized(session: Session, row: ArtifactRow, allowed: frozenset[str] | None) -> bool:
        """Require event ownership and all relevant attempt or run scopes before touching files."""
        if row.event_id is None:
            return False
        event = session.get(EventRow, row.event_id)
        if event is None or (row.run_id is not None and row.run_id != event.run_id):
            return False
        entities = set(
            session.scalars(
                select(EventEntityRow.entity).where(EventEntityRow.event_id == event.id)
            )
        )
        if not entities:
            return False
        if event.attempt_id is not None:
            attempt = session.get(AttemptRow, event.attempt_id)
            if attempt is None or attempt.run_id != event.run_id:
                return False
            scopes = set(
                session.scalars(
                    select(AttemptEntityRow.entity).where(AttemptEntityRow.attempt_id == attempt.id)
                )
            )
            if not scopes or not entities <= scopes:
                return False
            entities |= scopes
        elif event.run_id is not None:
            entities |= set(
                session.scalars(
                    union(
                        select(AttemptEntityRow.entity)
                        .join(AttemptRow)
                        .where(AttemptRow.run_id == event.run_id),
                        select(EventEntityRow.entity)
                        .join(EventRow)
                        .where(EventRow.run_id == event.run_id),
                    )
                )
            )
        return allowed is None or entities <= allowed

    def query(
        self, request: EvidenceQuery, *, allowed_entities: frozenset[str] | None = None
    ) -> EvidenceResult:
        """Return indistinguishable unavailable outcomes for absent and unauthorized artifacts."""
        result = EvidenceResult(artifact_id=request.artifact_id, availability="unavailable")
        with self.database.read() as session:
            row = session.get(ArtifactRow, str(request.artifact_id))
            if row is None or not self.authorized(session, row, allowed_entities):
                return result
            result.kind = row.kind
            if row.availability == "expired" or (
                row.expires_at is not None and row.expires_at <= datetime.now(UTC)
            ):
                result.availability = "expired"
                return result
            if row.availability != "available":
                return result
            if row.active:
                result.availability = "active"
                return result
            suffix = (
                ".txt"
                if row.kind in {"snapshot", "trace"}
                else ".png" if row.kind == "screenshot" else None
            )
            if suffix is None:
                result.availability = "unsupported"
                return result
            if row.relative_path != f"{row.id}{suffix}":
                return result
            path = self.root / row.relative_path
            return self.read(path, request, result, suffix)

    def read(
        self, path: Path, request: EvidenceQuery, result: EvidenceResult, suffix: str
    ) -> EvidenceResult:
        """Bound the open-file read and complete encoded response; reject symlinks and special files."""
        limit = min(request.max_response_bytes, self.CAPTURE_LIMIT)
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return result
                content = stream.read(limit + 1)
            if len(content) > limit:
                result.availability = "too_large"
                return result
            if suffix == ".txt":
                result.content = SecretRedactor().text(content.decode("utf-8"))
                result.size_bytes = len(result.content.encode("utf-8"))
                result.encoding, result.mime_type = "utf-8", "text/plain"
            elif content.startswith(b"\x89PNG\r\n\x1a\n"):
                result.content = base64.b64encode(content).decode("ascii")
                result.size_bytes = len(content)
                result.encoding, result.mime_type = "base64", "image/png"
            else:
                return result
        except OSError, UnicodeError:
            return result
        result.availability = "available"
        if len(result.model_dump_json().encode()) > request.max_response_bytes:
            return EvidenceResult(
                artifact_id=request.artifact_id, kind=result.kind, availability="too_large"
            )
        return result
