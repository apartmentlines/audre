"""Provide local status, safe retention and private diagnostic bundles without controlling plans."""

from __future__ import annotations

from audre.storage.database import Database

import json
import os
import socket
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select

from audre.config.loader import ConfigurationLoader
from audre.config.paths import Setup
from audre.diagnostics.artifacts import ArtifactStore
from audre.diagnostics.events import EventWriter
from audre.diagnostics.queries import DiagnosticQueries
from audre.diagnostics.runtime import RuntimeMetadata
from audre.diagnostics.stream import EventStream
from audre.domain.contracts import Contract, JsonObject, Outcome
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.event_queries import EventQuery, StatusQuery
from audre.plans.recovery import CrashRecovery
from audre.storage.locks import FileLease, Ownership, OwnershipUnavailable
from audre.storage.tables import ArtifactRow, EventRow, RunRow


class RetentionResult(Contract):
    """Count deleted diagnostic objects without confusing them with published records."""

    events: int = 0
    runs: int = 0
    artifacts: int = 0


class DiagnosticService:
    """Keep local maintenance and exports scoped to owned diagnostic resources."""

    def __init__(self, setup: Setup, writer: EventWriter) -> None:
        self.setup: Setup = setup
        self.writer: EventWriter = writer
        self.database: Database = writer.database
        self.queries: DiagnosticQueries = DiagnosticQueries(self.database, setup.paths.state_dir)
        self.artifacts: ArtifactStore = ArtifactStore(
            setup.paths.state_dir, self.database, setup.settings.diagnostics, writer.redactor
        )

    def reconcile(self) -> None:
        """Check local nonterminal runs only after acquiring their exact configured profile lease."""
        terminal = [str(outcome) for outcome in Outcome if outcome.terminal]
        host = socket.gethostname()
        with self.database.read() as session:
            candidates = list(
                session.execute(
                    select(RunRow.profile, RunRow.config_reference).where(
                        RunRow.owner_host == host, RunRow.outcome.not_in(terminal)
                    )
                )
            )
        loader = ConfigurationLoader(self.setup.paths.config_dir)
        for profile, reference in set(candidates):
            path = loader.path("profiles", profile).resolve()
            if str(path) != reference:
                continue
            try:
                with Ownership(self.database).profile(path):
                    CrashRecovery(self.writer).reconcile(reference, host, datetime.now(UTC))
            except OwnershipUnavailable:
                continue

    def maintain(self, now: datetime | None = None) -> RetentionResult:
        """Expire only inactive managed diagnostics; data and permanent provenance are untouched."""
        self.reconcile()
        now = now or datetime.now(UTC)
        result = RetentionResult()
        self.artifacts.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        lease = FileLease(self.artifacts.root / ".maintenance.lock")
        lease.acquire(timeout=5)
        try:
            self.expire_artifacts(now, result)
            self.expire_events(now, result)
        finally:
            lease.release()
        return result

    @staticmethod
    def terminal() -> list[str]:
        """Share the explicit terminal-state set between retention boundaries."""
        return [str(outcome) for outcome in Outcome if outcome.terminal]

    def expire_artifacts(self, now: datetime, result: RetentionResult) -> None:
        """Delete known inactive files and preserve availability tombstones for surviving events."""
        settings = self.setup.settings.diagnostics
        if not settings.delete_artifacts:
            return
        cutoff = now - timedelta(days=settings.artifact_retention_days)
        with self.database.transaction() as session:
            active_runs = select(RunRow.id).where(RunRow.outcome.not_in(self.terminal()))
            rows = session.scalars(
                select(ArtifactRow).where(
                    ArtifactRow.active.is_(False),
                    ArtifactRow.availability == "available",
                    ArtifactRow.created_at < cutoff,
                    or_(ArtifactRow.run_id.is_(None), ArtifactRow.run_id.not_in(active_runs)),
                )
            )
            for row in rows:
                path = self.artifacts.path(row.relative_path)
                if path.is_file():
                    path.unlink()
                    result.artifacts += 1
                row.availability = "expired"
                row.expires_at = now

    def expire_events(self, now: datetime, result: RetentionResult) -> None:
        """Keep active runs and independent record provenance while deleting expired audit rows."""
        settings = self.setup.settings.diagnostics
        if not settings.delete_events:
            return
        cutoff = now - timedelta(days=settings.event_retention_days)
        with self.database.transaction() as session:
            active_runs = select(RunRow.id).where(RunRow.outcome.not_in(self.terminal()))
            active_artifact_events = select(ArtifactRow.event_id).where(
                ArtifactRow.active.is_(True), ArtifactRow.event_id.is_not(None)
            )
            event_filters = (
                EventRow.occurred_at < cutoff,
                or_(EventRow.run_id.is_(None), EventRow.run_id.not_in(active_runs)),
                EventRow.id.not_in(active_artifact_events),
            )
            result.events = (
                session.scalar(select(func.count()).select_from(EventRow).where(*event_filters))
                or 0
            )
            identifiers = session.scalars(
                select(EventRow.id).where(*event_filters).order_by(EventRow.id)
            )
            EventStream.record_deletions(session, identifiers)
            session.execute(delete(EventRow).where(*event_filters))
            remaining_events = select(EventRow.run_id).where(EventRow.run_id.is_not(None))
            active_artifacts = select(ArtifactRow.run_id).where(
                ArtifactRow.active.is_(True), ArtifactRow.run_id.is_not(None)
            )
            run_filters = (
                RunRow.outcome.in_(self.terminal()),
                RunRow.finished_at < cutoff,
                RunRow.id.not_in(remaining_events),
                RunRow.id.not_in(active_artifacts),
            )
            result.runs = (
                session.scalar(select(func.count()).select_from(RunRow).where(*run_filters)) or 0
            )
            session.execute(delete(RunRow).where(*run_filters))

    def export(self, run_id: UUID) -> Path:
        """Create a private local ZIP with sanitized logs, metadata and supported evidence."""
        self.reconcile()
        summaries = self.queries.status(StatusQuery(run_id=run_id))
        if not summaries:
            raise ConfigurationError("Run not found; its diagnostic history may have expired")
        self.artifacts.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        lease = FileLease(self.artifacts.root / ".maintenance.lock")
        lease.acquire(timeout=30)
        identifier = uuid4()
        path = self.artifacts.root / f"{identifier}.zip"
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with (
                os.fdopen(descriptor, "wb") as stream,
                zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as bundle,
            ):
                self.bundle(bundle, run_id, summaries[0])
            now = datetime.now(UTC)
            with self.database.transaction() as session:
                session.add(
                    ArtifactRow(
                        id=str(identifier),
                        run_id=str(run_id),
                        relative_path=path.name,
                        kind="export",
                        created_at=now,
                        expires_at=(
                            now
                            + timedelta(
                                days=self.setup.settings.diagnostics.artifact_retention_days
                            )
                            if self.setup.settings.diagnostics.delete_artifacts
                            else None
                        ),
                        availability="available",
                        active=False,
                    )
                )
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        finally:
            lease.release()
        return path

    def bundle(self, bundle: zipfile.ZipFile, run_id: UUID, summary: JsonObject) -> None:
        """Stream event pages and report unavailable evidence without including browser or credential files."""
        self.write_json(bundle, "summary.json", summary)
        bundle.writestr(
            "README.txt",
            self.writer.redactor.text(
                f"AUDRE diagnostic export\nRun: {run_id}\nProfile: {summary['profile']}\n"
                + f"Outcome: {summary['outcome']}\nWarnings: {summary['warning_count']}\nErrors: {summary['error_count']}\n"
                + "See summary.json, events.jsonl, runtime.json and evidence.json.\n"
                + "Active-run summaries can change after export. No browser profiles or credential files are included.\n"
            ),
        )
        self.write_json(
            bundle,
            "runtime.json",
            RuntimeMetadata.snapshot(self.setup)
            | {
                "captured_at": datetime.now(UTC).isoformat(),
                "database_backend": self.database.engine.dialect.name,
            },
        )
        request = EventQuery(run_id=run_id, page_size=500, severity="debug", tail="all")
        with bundle.open("events.jsonl", "w") as stream:
            while True:
                page = self.queries.events(request)
                for event in page.events:
                    stream.write(
                        (
                            json.dumps(self.writer.redactor.data(event), ensure_ascii=False) + "\n"
                        ).encode()
                    )
                if page.next_cursor is None:
                    break
                request = request.model_copy(update={"cursor": page.next_cursor, "tail": None})
        self.write_json(
            bundle, "evidence.json", {"artifacts": [item for item in self.evidence(bundle, run_id)]}
        )

    def write_json(self, bundle: zipfile.ZipFile, name: str, value: JsonObject) -> None:
        """Apply export-time redaction even to previously sanitized persisted values."""
        bundle.writestr(
            name, json.dumps(self.writer.redactor.data(value), indent=2, ensure_ascii=False)
        )

    def evidence(self, bundle: zipfile.ZipFile, run_id: UUID) -> list[JsonObject]:
        """Copy bounded sanitized text and masked PNGs, never earlier export bundles."""
        with self.database.read() as session:
            rows = list(
                session.scalars(
                    select(ArtifactRow)
                    .where(ArtifactRow.run_id == str(run_id))
                    .order_by(ArtifactRow.created_at)
                )
            )
        manifest: list[JsonObject] = []
        for row in rows:
            item: JsonObject = {
                "id": row.id,
                "kind": row.kind,
                "availability": row.availability,
                "included": False,
            }
            if row.availability != "available":
                manifest.append(item)
                continue
            try:
                path = self.artifacts.path(row.relative_path)
                if not path.is_file():
                    item["availability"] = "unavailable"
                elif row.active:
                    item["reason"] = "active evidence is not copied"
                elif row.kind in {"snapshot", "trace"} and path.suffix == ".txt":
                    if path.stat().st_size > 16_777_216:
                        item["reason"] = "text evidence exceeds export byte limit"
                    else:
                        destination = f"evidence/{row.id}.txt"
                        bundle.writestr(
                            destination, self.writer.redactor.text(path.read_text(encoding="utf-8"))
                        )
                        item["included"], item["path"] = True, destination
                elif row.kind == "screenshot" and path.suffix == ".png":
                    if path.stat().st_size > 16_777_216:
                        item["reason"] = "image evidence exceeds export byte limit"
                    else:
                        content = path.read_bytes()
                        if content.startswith(b"\x89PNG\r\n\x1a\n"):
                            destination = f"evidence/{row.id}.png"
                            bundle.writestr(destination, content)
                            item["included"], item["path"] = True, destination
                        else:
                            item["reason"] = "invalid PNG evidence"
                else:
                    item["reason"] = "artifact is not supported text evidence"
            except OSError, UnicodeError, AudreError:
                item["availability"] = "unavailable"
            manifest.append(item)
        return manifest
