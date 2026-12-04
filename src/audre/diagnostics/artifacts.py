"""Store opt-in sanitized evidence only beneath managed diagnostic paths."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from audre.config.settings import DiagnosticsSettings
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import ArtifactReference, RunId
from audre.domain.errors import AudreError
from audre.storage.database import Database
from audre.storage.tables import ArtifactRow


class ArtifactStore:
    """Protect managed evidence while preserving explicit availability metadata."""

    def __init__(
        self,
        state_dir: Path,
        database: Database,
        settings: DiagnosticsSettings,
        redactor: SecretRedactor,
    ) -> None:
        self.root: Path = state_dir.resolve() / "diagnostics" / "artifacts"
        self.database: Database = database
        self.settings: DiagnosticsSettings = settings
        self.redactor: SecretRedactor = redactor

    def write_text(
        self,
        kind: Literal["snapshot", "trace", "export"],
        content: str,
        now: datetime,
        *,
        run_id: RunId | None = None,
        event_id: int | None = None,
        authentication_page: bool = False,
    ) -> ArtifactReference:
        """Write redacted text after capture controls, never capturing login pages."""
        if authentication_page:
            raise AudreError("Authentication page capture is prohibited")
        if kind == "snapshot" and not self.settings.snapshots:
            raise AudreError("Page snapshots are disabled")
        if kind == "trace" and not self.settings.traces:
            raise AudreError("Browser action traces are disabled")
        return self._write(
            kind, self.redactor.text(content).encode("utf-8"), ".txt", now, run_id, event_id
        )

    def write_screenshot(
        self, content: bytes, now: datetime, *, run_id: RunId
    ) -> ArtifactReference:
        """Store an already masked browser PNG after explicit capture opt-in."""
        if not self.settings.screenshots:
            raise AudreError("Browser screenshots are disabled")
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise AudreError("Screenshot is not a PNG")
        return self._write("screenshot", content, ".png", now, run_id, None)

    def _write(
        self,
        kind: Literal["snapshot", "trace", "export", "screenshot"],
        content: bytes,
        suffix: str,
        now: datetime,
        run_id: RunId | None,
        event_id: int | None,
    ) -> ArtifactReference:
        """Persist bounded private evidence and metadata, removing files on rollback."""
        if len(content) > 16_777_216:
            raise AudreError("Diagnostic evidence exceeds capture byte limit")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        identifier = uuid4()
        relative = f"{identifier}{suffix}"
        path = self.root / relative
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
            with self.database.transaction() as session:
                session.add(
                    ArtifactRow(
                        id=str(identifier),
                        event_id=event_id,
                        run_id=str(run_id.value) if run_id else None,
                        relative_path=relative,
                        kind=kind,
                        created_at=now,
                        expires_at=(
                            (now + timedelta(days=self.settings.artifact_retention_days))
                            if self.settings.delete_artifacts
                            else None
                        ),
                        availability="available",
                        active=False,
                    )
                )
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return ArtifactReference(id=identifier, kind=kind, availability="available")

    def path(self, relative: str) -> Path:
        """Reject corrupted or external artifact paths before any file operation."""
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root.resolve()) or path == self.root.resolve():
            raise AudreError("Artifact path escapes managed diagnostics")
        return path

    def reference(self, identifier: UUID) -> ArtifactReference:
        """Distinguish expired evidence from missing/unavailable files."""
        with self.database.read() as session:
            row = session.get(ArtifactRow, str(identifier))
            if row is None:
                raise AudreError("Unknown artifact")
            availability = row.availability
            if availability == "available" and not self.path(row.relative_path).is_file():
                availability = "unavailable"
            return ArtifactReference.model_validate(
                {"id": identifier, "kind": row.kind, "availability": availability}
            )
