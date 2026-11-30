"""Select current chronological matches using entity-bound SQL keyset pagination."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.orm import Session

from audre.domain.browse import (
    BrowseError,
    BrowsePage,
    BrowseRecord,
    BrowseRequest,
    BrowseView,
    RecordDetail,
)
from audre.domain.contracts import Entity
from audre.presentation.contracts import SchemaContext
from audre.storage.browse_catalog import BrowseCatalog, Classifier
from audre.storage.browse_ancestry import BrowseAncestry, TreePosition
from audre.storage.browse_cursors import BrowseCursor, BrowseCursorCodec
from audre.storage.browse_threads import BrowseThreads, ThreadSelection
from audre.storage.database import Database
from audre.storage.materialization import RecordMaterializer
from audre.storage.tables import RecordRow
from audre.storage.target_queries import TargetQueries

if TYPE_CHECKING:
    from audre.analytics.contracts import AnalyticsRequest


class BrowseQueries:
    """Own no sessions; reuse one engine with short snapshots for each complete view."""

    def __init__(
        self,
        database: Database,
        entities: Mapping[str, Entity] | None = None,
        classifier: Classifier | None = None,
        *,
        max_context_records: int = 2000,
    ) -> None:
        self.database = database
        self.catalog = BrowseCatalog(entities or {}, classifier)
        self.max_context_records = max_context_records

    def query(self, request: BrowseRequest) -> BrowsePage:
        """Read one bounded match page without calculating a header or dashboard."""
        with self.database.read() as session:
            return self.page(session, request)

    def detail(self, entity: str, record_id: int) -> RecordDetail:
        """Fetch complete committed values only through an explicit record inspection."""
        with self.database.read() as session:
            self.catalog.require_entity(session, entity)
            row = session.get(RecordRow, record_id)
            if row is None or row.entity != entity:
                raise BrowseError("Record not found in this entity.", "missing")
            schema = RecordMaterializer.schemas(session, [row])[0]
            return RecordDetail(
                record=RecordMaterializer.records(session, [row])[0],
                schema_context=SchemaContext.from_snapshot(
                    schema, self.catalog.entities.get(entity)
                ),
                watermark=self.catalog.watermark(session, entity),
                target_name=TargetQueries.names(session, entity, [row.target]).get(row.target),
            )

    def view(
        self, request: BrowseRequest, *, target_after: str | None = None, target_search: str = ""
    ) -> BrowseView:
        """Build browser metadata and record matches from the same committed snapshot."""
        with self.database.read() as session:
            page = self.page(session, request)
            return BrowseView(
                page=page,
                summary=self.catalog.summary(
                    session, request.entity, request.target, page.watermark
                ),
                tabs=self.catalog.tabs(session),
                targets=self.catalog.targets(
                    session,
                    request.entity,
                    after=target_after,
                    search=target_search,
                    selected=request.target,
                ),
                target_names=TargetQueries.names(
                    session,
                    request.entity,
                    {item.record.target for item in page.records}
                    | ({request.target} if request.target else set()),
                ),
            )

    @staticmethod
    def timestamp(request: BrowseRequest | AnalyticsRequest) -> ColumnElement[datetime | None]:
        """Select one shared timestamp column; never substitute for unknown source dates."""
        return {
            "source_posted": RecordRow.source_posted_at,
            "first_published": RecordRow.first_published_at,
            "content_changed": RecordRow.content_changed_at,
        }[request.time_field].__clause_element__()

    def matches(self, request: BrowseRequest | AnalyticsRequest) -> Select[RecordRow]:
        """Apply target and half-open UTC filters in SQL before ordering or limiting."""
        statement = self.catalog.records(request.entity, request.target)
        timestamp = self.timestamp(request)
        if request.since is not None:
            statement = statement.where(timestamp >= request.since)
        if request.until is not None:
            statement = statement.where(timestamp < request.until)
        return statement

    def ordered(self, statement: Select[RecordRow], request: BrowseRequest) -> Select[RecordRow]:
        """Sort nulls last in both directions, with a deterministic internal-ID tie break."""
        timestamp = self.timestamp(request)
        ordered_time = timestamp.asc() if request.order == "asc" else timestamp.desc()
        ordered_id = RecordRow.id.asc() if request.order == "asc" else RecordRow.id.desc()
        if self.database.engine.dialect.name in {"sqlite", "postgresql"}:
            return statement.order_by(ordered_time.nulls_last(), ordered_id)
        return statement.order_by(case((timestamp.is_(None), 1), else_=0), ordered_time, ordered_id)

    def after(
        self,
        statement: Select[RecordRow],
        request: BrowseRequest,
        cursor: BrowseCursor,
        *,
        inclusive: bool = False,
    ) -> Select[RecordRow]:
        """Continue inside or after the dated bucket without dropping unknown timestamps."""
        timestamp = self.timestamp(request)
        after_id = (
            RecordRow.id > cursor.record_id
            if request.order == "asc"
            else RecordRow.id < cursor.record_id
        )
        if inclusive:
            after_id = or_(after_id, RecordRow.id == cursor.record_id)
        if cursor.null_bucket == 1:
            return statement.where(timestamp.is_(None), after_id)
        if cursor.timestamp is None:
            raise BrowseError("Invalid dated cursor.")
        after_time = (
            timestamp > cursor.timestamp if request.order == "asc" else timestamp < cursor.timestamp
        )
        return statement.where(
            or_(timestamp.is_(None), after_time, and_(timestamp == cursor.timestamp, after_id))
        )

    @staticmethod
    def row_time(row: RecordRow, request: BrowseRequest) -> datetime | None:
        """Return the exact selected stored value used by SQL ordering."""
        return {
            "source_posted": row.source_posted_at,
            "first_published": row.first_published_at,
            "content_changed": row.content_changed_at,
        }[request.time_field]

    def page(self, session: Session, request: BrowseRequest) -> BrowsePage:
        """Materialize only limited matches, schemas and batched permanent provenance."""
        self.catalog.require_entity(session, request.entity)
        watermark = self.catalog.watermark(session, request.entity)
        fingerprint = BrowseCursorCodec.fingerprint(request, self.database.cursor_identity())
        cursor = (
            BrowseCursorCodec.decode(request.cursor, fingerprint, watermark)
            if request.cursor
            else None
        )
        statement = self.matches(request)
        thread = (
            BrowseThreads.resolve(session, request, self.max_context_records)
            if request.view == "thread"
            else None
        )
        if thread is not None:
            statement = statement.where(
                RecordRow.id.in_(select(thread.members.c.id)), RecordRow.id != thread.anchor.id
            )
        total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        selection = self.after(statement, request, cursor) if cursor else statement
        if thread is not None and request.focus is not None and request.focus != thread.anchor.id:
            focus = session.scalar(statement.where(RecordRow.id == request.focus))
            if focus is None:
                raise BrowseError("Focused record is not in this thread.", "missing")
            focus_time = self.row_time(focus, request)
            selection = self.after(
                statement,
                request,
                BrowseCursor(
                    fingerprint=fingerprint,
                    watermark=watermark,
                    null_bucket=1 if focus_time is None else 0,
                    timestamp=focus_time,
                    record_id=focus.id,
                ),
                inclusive=True,
            )
        rows = list(session.scalars(self.ordered(selection, request).limit(request.page_size + 1)))
        has_more = len(rows) > request.page_size
        rows = rows[: request.page_size]
        following = None
        if has_more:
            timestamp = self.row_time(rows[-1], request)
            following = BrowseCursorCodec.encode(
                BrowseCursor(
                    fingerprint=fingerprint,
                    watermark=watermark,
                    null_bucket=1 if timestamp is None else 0,
                    timestamp=timestamp,
                    record_id=rows[-1].id,
                )
            )
        return self.materialize(session, request, rows, total, watermark, following, thread)

    def materialize(
        self,
        session: Session,
        request: BrowseRequest,
        rows: list[RecordRow],
        total: int,
        watermark: int,
        following: str | None,
        thread: ThreadSelection | None,
    ) -> BrowsePage:
        """Expand only selected ancestry and keep the thread root outside match slots."""
        match_ids = {row.id for row in rows}
        seeds = [*rows, thread.anchor] if thread is not None else rows
        context = (
            BrowseAncestry.expand(session, seeds, self.max_context_records)
            if request.view != "chronological"
            else {row.id: row for row in rows}
        )
        positions = (
            BrowseAncestry.arrange(
                context, rows, lambda row: self.row_time(row, request), request.order == "desc"
            )
            if request.view != "chronological"
            else [TreePosition(record_id=row.id, depth=0, group_id=row.id) for row in rows]
        )
        ordered = [context[position.record_id] for position in positions]
        schemas = [
            SchemaContext.from_snapshot(value, self.catalog.entities.get(str(value["entity"])))
            for value in RecordMaterializer.schemas(session, ordered)
        ]
        return BrowsePage(
            records=[
                BrowseRecord(
                    record=record,
                    is_match=record.id in match_ids,
                    group_id=position.group_id,
                    depth=position.depth,
                    boundary=position.boundary,
                )
                for record, position in zip(
                    RecordMaterializer.records(session, ordered), positions, strict=True
                )
            ],
            schemas=schemas,
            total_matches=total,
            watermark=watermark,
            next_cursor=following,
            notices=(
                ["Unavailable root; showing collected fragments with explicit root evidence."]
                if thread and thread.unavailable_root
                else []
            ),
        )
