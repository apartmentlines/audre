"""Preview and prune expirable diagnostics while collections are exclusively excluded."""

from __future__ import annotations

import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import Field
from sqlalchemy import (
    SQLColumnExpression,
    Select,
    and_,
    delete,
    false,
    func,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from audre.config.settings import DiagnosticsSettings
from audre.config.loader import ConfigurationLoader
from audre.diagnostics.artifacts import ArtifactStore
from audre.diagnostics.compaction import CompactionResult, SQLiteCompaction
from audre.diagnostics.operation_progress import OperationProgress
from audre.diagnostics.stream import EventStream
from audre.domain.contracts import Contract, Outcome
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database
from audre.storage.locks import FileLease, Ownership, OwnershipUnavailable
from audre.storage.tables import ArtifactRow, AttemptRow, EventEntityRow, EventRow, RunRow


class CleanupRequest(Contract):
    """Apply optional retention overrides to this invocation only."""

    keep_events: timedelta | None = Field(default=None, gt=timedelta(0))
    keep_summaries: timedelta | None = Field(default=None, gt=timedelta(0))
    keep_artifacts: timedelta | None = Field(default=None, gt=timedelta(0))
    keep_run: list[UUID] = Field(default_factory=list)
    include_exports: bool = False


class CleanupCounts(Contract):
    """Separate database deletions, evidence expiration, and actual file bytes."""

    events: int = 0
    event_entities: int = 0
    runs: int = 0
    attempts: int = 0
    artifacts: int = 0
    artifact_files: int = 0
    artifact_bytes: int = 0
    artifact_metadata: int = 0


class ProtectedRun(Contract):
    """Explain why an otherwise old run is kept."""

    id: str
    profile: str
    reasons: list[str]


class CleanupPreview(Contract):
    """Describe effective policy and deletion counts at one fixed cutoff instant."""

    event_cutoff: datetime | None
    summary_cutoff: datetime | None
    artifact_cutoff: datetime | None
    include_exports: bool
    protected_runs: list[ProtectedRun]
    counts: CleanupCounts = Field(default_factory=CleanupCounts)
    compaction: CompactionResult | None = None


class CleanupSelection:
    """Share predicates between preview and bounded deletion transactions."""

    def __init__(self, preview: CleanupPreview) -> None:
        self.preview: CleanupPreview = preview
        self.protected: list[str] = [run.id for run in preview.protected_runs]

    def old_runs(self, cutoff: datetime) -> Select[str]:
        """Retain complete run histories until the completion time ages out."""
        return select(RunRow.id).where(
            RunRow.outcome.in_([str(value) for value in Outcome if value.terminal]),
            RunRow.finished_at < cutoff,
            RunRow.id.not_in(self.protected),
        )

    def age(
        self,
        run_id: SQLColumnExpression[str | None],
        stamp: SQLColumnExpression[datetime],
        cutoff: datetime,
    ) -> ColumnElement[bool]:
        """Use event/file age only when there is no owning run."""
        return or_(and_(run_id.is_(None), stamp < cutoff), run_id.in_(self.old_runs(cutoff)))

    def events(self) -> ColumnElement[bool]:
        """Preserve active evidence references even for an otherwise expired run."""
        cutoff = self.preview.event_cutoff
        if cutoff is None:
            return false()
        active = select(ArtifactRow.event_id).where(
            ArtifactRow.active.is_(True), ArtifactRow.event_id.is_not(None)
        )
        return and_(
            self.age(EventRow.run_id, EventRow.occurred_at, cutoff), EventRow.id.not_in(active)
        )

    def artifacts(self) -> ColumnElement[bool]:
        """Expire eligible inactive captures, preserving exported bundles unless requested."""
        cutoff = self.preview.artifact_cutoff
        if cutoff is None:
            return false()
        owning_run = func.coalesce(
            ArtifactRow.run_id,
            select(EventRow.run_id).where(EventRow.id == ArtifactRow.event_id).scalar_subquery(),
        )
        return and_(
            ArtifactRow.active.is_(False),
            ArtifactRow.availability == "available",
            self.age(owning_run, ArtifactRow.created_at, cutoff),
            ArtifactRow.created_at < cutoff,
            true() if self.preview.include_exports else ArtifactRow.kind != "export",
        )

    def runs(self) -> ColumnElement[bool]:
        """Delete old summaries only after their retained events and active evidence are gone."""
        cutoff = self.preview.summary_cutoff
        if cutoff is None:
            return false()
        remaining_events = select(EventRow.run_id).where(
            EventRow.run_id.is_not(None), ~self.events()
        )
        active_artifacts = select(ArtifactRow.run_id).where(
            ArtifactRow.active.is_(True), ArtifactRow.run_id.is_not(None)
        )
        return and_(
            RunRow.id.in_(self.old_runs(cutoff)),
            RunRow.id.not_in(remaining_events),
            RunRow.id.not_in(active_artifacts),
        )

    def tombstones(self) -> ColumnElement[bool]:
        """Remove expired metadata only when neither retained events nor summaries need it."""
        if self.preview.artifact_cutoff is None:
            return false()
        deleted_events = select(EventRow.id).where(self.events())
        deleted_runs = select(RunRow.id).where(self.runs())
        return and_(
            ArtifactRow.active.is_(False),
            or_(ArtifactRow.availability == "expired", self.artifacts()),
            or_(ArtifactRow.event_id.is_(None), ArtifactRow.event_id.in_(deleted_events)),
            or_(ArtifactRow.run_id.is_(None), ArtifactRow.run_id.in_(deleted_runs)),
            true() if self.preview.include_exports else ArtifactRow.kind != "export",
        )


class DiagnosticCleanup:
    """Preview and delete diagnostics only through an explicitly requested cleanup."""

    batch_size: int = 250

    def __init__(
        self,
        database: Database,
        settings: DiagnosticsSettings,
        artifacts: ArtifactStore,
        configuration: ConfigurationLoader,
    ) -> None:
        self.database: Database = database
        self.settings: DiagnosticsSettings = settings
        self.artifacts: ArtifactStore = artifacts
        self.configuration: ConfigurationLoader = configuration

    @contextmanager
    def ownership(self) -> Generator[None]:
        """Prevent new collections and coordinate with diagnostic exports for the whole command."""
        with Ownership(self.database).collection(cleanup=True):
            with self.database.read() as session:
                active = session.scalar(
                    select(RunRow.id)
                    .where(
                        RunRow.outcome.not_in([str(value) for value in Outcome if value.terminal])
                    )
                    .limit(1)
                )
            if active is not None:
                raise OwnershipUnavailable(
                    f"Run {active} is nonterminal; wait for collection or run audre status "
                    + "to reconcile abandoned local runs"
                )
            with FileLease(self.artifacts.root / ".maintenance.lock"):
                yield

    def execute(
        self,
        request: CleanupRequest,
        confirm: Callable[[CleanupPreview], bool],
        *,
        dry_run: bool = False,
        now: datetime | None = None,
        notify: Callable[[str], None] | None = None,
    ) -> CleanupPreview | None:
        """Hold ownership across preview, confirmation, and all deletion batches."""
        progress = OperationProgress("Diagnostic cleanup", notify)
        progress.report("waiting for maintenance ownership")
        with self.ownership():
            progress.report("preparing preview")
            instant = now or datetime.now(UTC)
            preview = self.preview(request, instant, progress=progress)
            compaction = SQLiteCompaction(self.database)
            if self.database.engine.dialect.name == "sqlite":
                preview.compaction = compaction.inspect()
            if dry_run:
                return preview
            if not confirm(preview):
                return None
            preview.counts = self.remove(CleanupSelection(preview), instant, progress=progress)
            if preview.compaction is not None:
                progress.report("compacting database")
                compaction.compact(preview.compaction)
            progress.report(
                (
                    "completed"
                    if preview.compaction is None or preview.compaction.error is None
                    else "compaction failed"
                ),
                self.count_summary(preview.counts),
            )
            return preview

    def preview(
        self, request: CleanupRequest, now: datetime, *, progress: OperationProgress | None = None
    ) -> CleanupPreview:
        """Compute effective cutoffs without changing audit rows or evidence files."""
        settings = self.settings
        try:
            preview = CleanupPreview(
                event_cutoff=(
                    now - (request.keep_events or timedelta(days=settings.event_retention_days))
                    if settings.delete_events or request.keep_events is not None
                    else None
                ),
                summary_cutoff=(
                    now - (request.keep_summaries or timedelta(days=settings.run_retention_days))
                    if settings.delete_events or request.keep_summaries is not None
                    else None
                ),
                artifact_cutoff=(
                    now
                    - (request.keep_artifacts or timedelta(days=settings.artifact_retention_days))
                    if settings.delete_artifacts or request.keep_artifacts is not None
                    else None
                ),
                include_exports=request.include_exports,
                protected_runs=self.protected_runs(request),
            )
        except OverflowError as exc:
            raise ConfigurationError("Retention duration exceeds the supported date range") from exc
        selection = CleanupSelection(preview)
        with self.database.read() as session:
            counts = preview.counts
            events = select(EventRow.id).where(selection.events())
            runs = select(RunRow.id).where(selection.runs())
            if progress is not None:
                progress.report("counting expired events")
            counts.events = self.count(session, events)
            counts.event_entities = self.count(
                session, select(EventEntityRow.event_id).where(EventEntityRow.event_id.in_(events))
            )
            if progress is not None:
                progress.report("counting expired runs", f"{counts.events} events selected")
            counts.runs = self.count(session, runs)
            counts.attempts = self.count(
                session, select(AttemptRow.id).where(AttemptRow.run_id.in_(runs))
            )
            if progress is not None:
                progress.report("counting expired artifacts", f"{counts.runs} runs selected")
            counts.artifacts = self.count(
                session, select(ArtifactRow.id).where(selection.artifacts())
            )
            counts.artifact_metadata = self.count(
                session, select(ArtifactRow.id).where(selection.tombstones())
            )
            paths = list(
                session.scalars(select(ArtifactRow.relative_path).where(selection.artifacts()))
            )
        if progress is not None:
            progress.report("inspecting artifact files")
        for index, relative in enumerate(paths, start=1):
            path = self.artifacts.path(relative)
            if path.is_file():
                counts.artifact_files += 1
                counts.artifact_bytes += path.stat().st_size
            if progress is not None:
                progress.report("inspecting artifact files", f"{index}/{len(paths)} checked")
        return preview

    def protected_runs(self, request: CleanupRequest) -> list[ProtectedRun]:
        """Keep the latest finished run per configured profile and explicit run selections."""
        profiles = [
            (str(self.configuration.path("profiles", path.stem).resolve()), path.stem)
            for path in (self.configuration.config_dir / "profiles").glob("*.toml")
            if path.is_file()
        ]
        ranked = select(
            RunRow.id,
            func.row_number()
            .over(
                partition_by=(RunRow.config_reference, RunRow.profile),
                order_by=(RunRow.finished_at.desc(), RunRow.id.desc()),
            )
            .label("position"),
        ).where(
            RunRow.finished_at.is_not(None),
            tuple_(RunRow.config_reference, RunRow.profile).in_(profiles),
        )
        latest = ranked.subquery()
        with self.database.read() as session:
            latest_ids = set(session.scalars(select(latest.c.id).where(latest.c.position == 1)))
            requested = {str(value) for value in request.keep_run}
            rows = list(
                session.scalars(
                    select(RunRow)
                    .where(RunRow.id.in_(latest_ids | requested))
                    .order_by(RunRow.profile, RunRow.id)
                )
            )
            if requested - {row.id for row in rows}:
                raise ConfigurationError("A --keep-run ID was not found in this installation")
            return [
                ProtectedRun(
                    id=row.id,
                    profile=row.profile,
                    reasons=(
                        (["latest completed run"] if row.id in latest_ids else [])
                        + (["explicitly preserved"] if row.id in requested else [])
                    ),
                )
                for row in rows
            ]

    @staticmethod
    def count(session: Session, statement: Select[str] | Select[int]) -> int:
        """Count a selection without materializing its rows."""
        return session.scalar(select(func.count()).select_from(statement.subquery())) or 0

    @staticmethod
    def count_summary(counts: CleanupCounts) -> str:
        """Show committed cleanup counts without claiming unprocessed work is complete."""
        return (
            f"{counts.events} events, {counts.runs} runs, {counts.attempts} attempts deleted; "
            f"{counts.artifacts} artifacts expired, {counts.artifact_metadata} metadata rows deleted"
        )

    def remove(
        self,
        selection: CleanupSelection,
        now: datetime,
        *,
        progress: OperationProgress | None = None,
    ) -> CleanupCounts:
        """Commit bounded batches so cleanup does not monopolize the SQLite writer."""
        result = CleanupCounts()
        self.expire_files(selection, result, now, progress=progress)
        if progress is not None:
            progress.report("deleting events", self.count_summary(result))
        while True:
            with self.database.transaction() as session:
                identifiers = list(
                    session.scalars(
                        select(EventRow.id)
                        .where(selection.events())
                        .order_by(EventRow.id)
                        .limit(self.batch_size)
                    )
                )
                if not identifiers:
                    break
                result.event_entities += self.count(
                    session,
                    select(EventEntityRow.event_id).where(EventEntityRow.event_id.in_(identifiers)),
                )
                EventStream.record_deletions(session, identifiers)
                session.execute(delete(EventRow).where(EventRow.id.in_(identifiers)))
                result.events += len(identifiers)
            logging.getLogger(__name__).debug("Expired %d diagnostic events", result.events)
            if progress is not None:
                progress.report("deleting events", self.count_summary(result))
        if progress is not None:
            progress.report("deleting runs", self.count_summary(result))
        while True:
            with self.database.transaction() as session:
                identifiers = list(
                    session.scalars(
                        select(RunRow.id).where(selection.runs()).limit(self.batch_size)
                    )
                )
                if not identifiers:
                    break
                result.attempts += self.count(
                    session, select(AttemptRow.id).where(AttemptRow.run_id.in_(identifiers))
                )
                session.execute(delete(RunRow).where(RunRow.id.in_(identifiers)))
                result.runs += len(identifiers)
            if progress is not None:
                progress.report("deleting runs", self.count_summary(result))
        if progress is not None:
            progress.report("deleting artifact metadata", self.count_summary(result))
        while True:
            with self.database.transaction() as session:
                identifiers = list(
                    session.scalars(
                        select(ArtifactRow.id).where(selection.tombstones()).limit(self.batch_size)
                    )
                )
                if not identifiers:
                    break
                session.execute(delete(ArtifactRow).where(ArtifactRow.id.in_(identifiers)))
                result.artifact_metadata += len(identifiers)
            if progress is not None:
                progress.report("deleting artifact metadata", self.count_summary(result))
        return result

    def expire_files(
        self,
        selection: CleanupSelection,
        result: CleanupCounts,
        now: datetime,
        *,
        progress: OperationProgress | None = None,
    ) -> None:
        """Expire files with resumable tombstones; a retry tolerates an already removed file."""
        if progress is not None:
            progress.report("expiring artifact files", self.count_summary(result))
        while True:
            with self.database.read() as session:
                files = list(
                    session.execute(
                        select(ArtifactRow.id, ArtifactRow.relative_path)
                        .where(selection.artifacts())
                        .limit(self.batch_size)
                    )
                )
            if not files:
                return
            for identifier, relative in files:
                path = self.artifacts.path(relative)
                if path.is_file():
                    size = path.stat().st_size
                    path.unlink()
                    result.artifact_files += 1
                    result.artifact_bytes += size
                with self.database.transaction() as session:
                    row = session.get(ArtifactRow, identifier)
                    if row is not None:
                        row.availability = "expired"
                        row.expires_at = now
                        result.artifacts += 1
                if progress is not None:
                    progress.report("expiring artifact files", self.count_summary(result))
