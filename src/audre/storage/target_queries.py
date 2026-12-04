"""Read target descriptions and observations without collection or mutation."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

from sqlalchemy import ColumnElement, Select, and_, func, or_, select, true, union
from sqlalchemy.orm import Session

from audre.domain.browse import BrowseError, TargetPage
from audre.domain.target_views import (
    MembershipObservation,
    MembershipPage,
    TargetInfo,
    TargetListing,
    TargetSelection,
)
from audre.storage.database import Database
from audre.storage.tables import (
    EntityRow,
    FeedTrackingRow,
    RecordRow,
    TargetMetricRow,
    TargetResolutionRow,
    TargetRow,
)


class TargetQueries:
    """Share entity-scoped target discovery and metadata between all local readers."""

    def __init__(self, database: Database, configured: Collection[str] = ()) -> None:
        self.database: Database = database
        self.configured: set[str] = set(configured)

    def require_entity(self, session: Session, entity: str) -> None:
        """Allow configured empty entities and stored-only namespaces."""
        if entity not in self.configured and session.get(EntityRow, entity) is None:
            raise BrowseError("Entity not found.", "missing")

    @staticmethod
    def predicate(
        column: ColumnElement[str | None], entity: str, target: str
    ) -> ColumnElement[bool]:
        """Match canonical and stored requested aliases using entity-scoped SQL evidence."""
        canonical = func.coalesce(
            select(TargetResolutionRow.resolved)
            .where(TargetResolutionRow.entity == entity, TargetResolutionRow.requested == target)
            .scalar_subquery(),
            target,
        )
        aliases = select(TargetResolutionRow.requested).where(
            TargetResolutionRow.entity == entity, TargetResolutionRow.resolved == canonical
        )
        return or_(column == canonical, column.in_(aliases))

    @staticmethod
    def identifiers(entity: str | None) -> Select[str]:
        """Include metadata, records, verified empty feeds and retained aliases."""
        values = union(
            *(
                select(column.label("target")).where(
                    table.entity == entity if entity is not None else true()
                )
                for table, column in (
                    (TargetRow, TargetRow.canonical_target),
                    (RecordRow, RecordRow.target),
                    (FeedTrackingRow, FeedTrackingRow.target),
                    (TargetResolutionRow, TargetResolutionRow.resolved),
                )
            )
        ).subquery()
        return select(values.c.target)

    @staticmethod
    def names(session: Session, entity: str | None, targets: Collection[str]) -> dict[str, str]:
        """Batch labels, falling back to identifiers when cross-entity names disagree."""
        if not targets:
            return {}
        rows = session.execute(
            select(TargetRow.canonical_target, TargetRow.name).where(
                TargetRow.canonical_target.in_(targets),
                TargetRow.entity == entity if entity is not None else true(),
            )
        )
        names: dict[str, set[str | None]] = {}
        for target, name in rows:
            names.setdefault(target, set()).add(name)
        result: dict[str, str] = {}
        for target, values in names.items():
            if len(values) == 1:
                name = next(iter(values))
                if name is not None:
                    result[target] = name
        return result

    @classmethod
    def choices(
        cls,
        session: Session,
        entity: str | None,
        *,
        search: str = "",
        after: str | None = None,
        limit: int = 100,
        selected: str | None = None,
    ) -> TargetPage:
        """Search identifiers and names in SQL before applying deterministic pagination."""
        if not 1 <= limit <= 200 or len(search) > 4096 or (after is not None and len(after) > 4096):
            raise BrowseError("Invalid target selection; reset target search.")
        values = cls.identifiers(entity).subquery()
        statement = select(values.c.target).order_by(values.c.target).limit(limit + 1)
        if after is not None:
            statement = statement.where(values.c.target > after)
        if search:
            named = select(TargetRow.canonical_target).where(
                TargetRow.entity == entity if entity is not None else true(),
                TargetRow.name.icontains(search, autoescape=True),
            )
            statement = statement.where(
                or_(values.c.target.icontains(search, autoescape=True), values.c.target.in_(named))
            )
        targets = list(session.scalars(statement))
        page = targets[:limit]
        return TargetPage(
            targets=page,
            names=cls.names(session, entity, {*page, *([selected] if selected else [])}),
            next_after=page[-1] if len(targets) > limit else None,
        )

    @staticmethod
    def details(session: Session, entity: str, targets: list[str]) -> list[TargetInfo]:
        """Fetch descriptions and latest measurements in batches, including latest nulls."""
        if not targets:
            return []
        rows = list(
            session.scalars(
                select(TargetRow).where(
                    TargetRow.entity == entity, TargetRow.canonical_target.in_(targets)
                )
            )
        )
        by_target = {row.canonical_target: row for row in rows}
        if len(by_target) != len(rows):
            raise BrowseError("Target metadata has ambiguous site identities.", "corrupt")
        ranked = (
            select(
                TargetMetricRow.target_id,
                TargetMetricRow.member_count,
                TargetMetricRow.observed_at,
                func.row_number()
                .over(
                    partition_by=TargetMetricRow.target_id,
                    order_by=(
                        TargetMetricRow.observed_at.desc(),
                        TargetMetricRow.publication_id.desc(),
                    ),
                )
                .label("position"),
            )
            .where(TargetMetricRow.target_id.in_([row.id for row in rows]))
            .subquery()
        )
        metrics = {
            row.target_id: row
            for row in session.execute(select(ranked).where(ranked.c.position == 1))
        }
        result: list[TargetInfo] = []
        for target in targets:
            info = TargetInfo(entity=entity, target=target)
            row = by_target.get(target)
            if row is not None:
                info.site = row.site
                info.name = row.name
                info.description = row.description
                info.source_created_at = row.source_created_at
                info.first_observed_at = row.first_observed_at
                info.last_observed_at = row.last_observed_at
                metric = metrics.get(row.id)
                if metric is not None:
                    info.member_count = metric.member_count
                    info.member_count_observed_at = metric.observed_at
            result.append(info)
        return result

    def listing(self, selection: TargetSelection) -> TargetListing:
        """Read one complete inventory page from a short snapshot."""
        with self.database.read() as session:
            self.require_entity(session, selection.entity)
            page = self.choices(
                session,
                selection.entity,
                search=selection.search,
                after=selection.after,
                limit=selection.limit,
            )
            return TargetListing(
                targets=self.details(session, selection.entity, page.targets),
                next_after=page.next_after,
            )

    def detail(self, entity: str, target: str) -> TargetInfo:
        """Resolve a stored alias and require a target within the requested entity."""
        with self.database.read() as session:
            return self.detail_in(session, entity, target)

    def detail_in(self, session: Session, entity: str, target: str) -> TargetInfo:
        """Share detail lookup with the same-snapshot web history view."""
        self.require_entity(session, entity)
        if not target or len(target) > 4096:
            raise BrowseError("Choose a valid stored target.")
        target = self.resolve(session, entity, target)
        identifiers = self.identifiers(entity).subquery()
        if (
            session.scalar(select(identifiers.c.target).where(identifiers.c.target == target))
            is None
        ):
            raise BrowseError("Target not found in this entity.", "missing")
        return self.details(session, entity, [target])[0]

    @staticmethod
    def resolve(session: Session, entity: str, target: str) -> str:
        """Resolve only aliases stored within the selected entity."""
        resolved = session.scalar(
            select(TargetResolutionRow.resolved).where(
                TargetResolutionRow.entity == entity, TargetResolutionRow.requested == target
            )
        )
        return resolved if resolved is not None else target

    @staticmethod
    def history(
        session: Session,
        info: TargetInfo,
        *,
        before: str | None = None,
        limit: int = 100,
        since: datetime | None = None,
        until: datetime | None = None,
        horizon: int | None = None,
    ) -> MembershipPage:
        """Return exact observations ordered by time, using publication only to break ties."""
        if not 1 <= limit <= 200:
            raise BrowseError("Invalid membership history page size.")
        statement = (
            select(TargetMetricRow)
            .join(TargetRow)
            .where(TargetRow.entity == info.entity, TargetRow.canonical_target == info.target)
        )
        if since is not None:
            statement = statement.where(TargetMetricRow.observed_at >= since)
        if until is not None:
            statement = statement.where(TargetMetricRow.observed_at < until)
        if horizon is not None:
            statement = statement.where(TargetMetricRow.publication_id <= horizon)
        if before is not None:
            try:
                raw_time, raw_id = before.rsplit("|", 1)
                observed_at, publication_id = datetime.fromisoformat(raw_time), int(raw_id)
                if (
                    observed_at.tzinfo is None
                    or not 1 <= publication_id <= 2**63 - 1
                    or len(before) > 100
                ):
                    raise ValueError("Invalid boundary")
            except ValueError as exc:
                raise BrowseError(
                    "Invalid membership history boundary; open the latest observations."
                ) from exc
            statement = statement.where(
                or_(
                    TargetMetricRow.observed_at < observed_at,
                    and_(
                        TargetMetricRow.observed_at == observed_at,
                        TargetMetricRow.publication_id < publication_id,
                    ),
                )
            )
        rows = list(
            session.scalars(
                statement.order_by(
                    TargetMetricRow.observed_at.desc(), TargetMetricRow.publication_id.desc()
                ).limit(limit + 1)
            )
        )
        page = rows[:limit]
        return MembershipPage(
            observations=[
                MembershipObservation(
                    observed_at=row.observed_at,
                    member_count=row.member_count,
                    publication_id=row.publication_id,
                )
                for row in page
            ],
            next_before=(
                f"{page[-1].observed_at.isoformat()}|{page[-1].publication_id}"
                if len(rows) > limit
                else None
            ),
        )
