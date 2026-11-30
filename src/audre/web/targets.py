"""Serve target inventories and details with bounded membership history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from flask import g, render_template, request, url_for
from pydantic import ValidationError

from audre.domain.browse import BrowseError
from audre.domain.target_views import TargetSelection
from audre.presentation.links import PublicLink
from audre.storage.target_queries import TargetQueries
from audre.web.charts import Charts
from audre.web.parameters import WebParameters

if TYPE_CHECKING:
    from audre.web.app import WebApplication


class TargetRoutes:
    """Keep target navigation entity-scoped and independent of record date filters."""

    def __init__(self, application: WebApplication) -> None:
        self.application = application
        self.queries = TargetQueries(application.browse.database, application.entities)
        application.app.add_url_rule("/entities/<entity>/targets", "targets", self.listing)
        application.app.add_url_rule("/entities/<entity>/target", "target_detail", self.detail)

    def listing(self, entity: str) -> str:
        """List metadata and current membership without requiring stored discussions."""
        g.reset_url = url_for("targets", entity=entity)
        raw = WebParameters.validate(request.args, {"search", "after", "limit"})
        try:
            selection = TargetSelection.model_validate({"entity": entity, **raw})
        except ValidationError as exc:
            raise BrowseError("Invalid target filters; choose a page size from 1 to 200.") from exc
        page = self.queries.listing(selection)
        configured = self.application.entities.get(entity)
        with self.queries.database.read() as session:
            tabs = self.application.browse.catalog.tabs(session)
        return render_template(
            "targets.html",
            title=f"{configured.display_name if configured else entity} · Targets",
            entity=entity,
            page=page,
            selection=selection,
            time=Charts.time,
            tabs=tabs,
            is_targets=True,
            next_url=(
                url_for(
                    "targets",
                    entity=entity,
                    search=selection.search,
                    limit=selection.limit,
                    after=page.next_after,
                )
                if page.next_after
                else None
            ),
        )

    def detail(self, entity: str) -> str:
        """Show current metadata and a coherent page of exact dated measurements."""
        g.reset_url = url_for("targets", entity=entity)
        raw = WebParameters.validate(request.args, {"target", "before"})
        with self.queries.database.read() as session:
            info = self.queries.detail_in(session, entity, raw.get("target", ""))
            history = self.queries.history(session, info, before=raw.get("before"))
        return render_template(
            "target.html",
            title=info.name or info.target,
            entity=entity,
            info=info,
            history=history,
            chart=Charts.membership(history),
            time=Charts.time,
            source_url=PublicLink.validate(info.target),
            is_targets=True,
            latest_url=url_for("target_detail", entity=entity, target=info.target),
            next_url=(
                url_for(
                    "target_detail", entity=entity, target=info.target, before=history.next_before
                )
                if history.next_before
                else None
            ),
        )
