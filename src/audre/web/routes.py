"""Serve entity views through ordinary validated GET forms and shared templates."""

from __future__ import annotations

from audre.storage.browse import BrowseQueries

from flask import Response as FlaskResponse, g, redirect, render_template, request, url_for
from werkzeug.wrappers import Response

from audre.domain.browse import BrowseRecord, BrowseRequest
from audre.presentation.inspection import RecordInspection
from audre.web.parameters import WebParameters
from audre.web.viewmodels import CardBuilder, CardLayout
from audre.web.charts import Charts
from audre.web.targets import TargetRoutes
from audre.web.search import SearchRoutes
from audre.web.services import WebServices


class WebRoutes:
    """Assemble detached page models while keeping templates free of storage calls."""

    def __init__(self, application: WebServices) -> None:
        self.application: WebServices = application
        self.browse: BrowseQueries = application.browse
        self.cards: CardBuilder = CardBuilder(application.presentation)
        self.targets: TargetRoutes = TargetRoutes(application)
        self.search: SearchRoutes = SearchRoutes(application)
        app = application.app
        app.add_url_rule("/", "index", self.index)
        app.add_url_rule("/entities/<entity>", "entity", self.entity)
        app.add_url_rule("/analytics", "analytics", self.analytics)
        app.add_url_rule("/entities/<entity>/analytics", "entity_analytics", self.entity_analytics)
        app.add_url_rule("/entities/<entity>/threads/<int:record_id>", "thread", self.thread)
        app.add_url_rule(
            "/entities/<entity>/records/<int:record_id>", "record_detail", self.record_detail
        )
        app.add_url_rule(
            "/entities/<entity>/records/<int:record_id>/data", "record_data", self.record_data
        )

    def index(self) -> str | Response:
        """Choose the first deterministic entity, or explain an empty installation."""
        WebParameters.validate(request.args, set())
        with self.browse.database.read() as session:
            tabs = self.browse.catalog.tabs(session)
        if tabs:
            return redirect(url_for("entity", entity=tabs[0].name))
        return render_template("empty.html", title="Your collected data")

    def entity(self, entity: str) -> str:
        """Render a complete filtered view with an all-time, same-snapshot header."""
        return self.records(entity)

    def records(self, entity: str, record_id: int | None = None) -> str:
        """Share cards and navigation for nested, flat and focused thread views."""
        g.reset_url = url_for("entity", entity=entity)
        g.smaller_url = url_for("entity", entity=entity, page_size=1)
        if record_id is not None:
            g.detail_url = url_for("record_detail", entity=entity, record_id=record_id)
        selection, origin = WebParameters.browse(
            entity, request.args, self.application.settings.page_size, record_id
        )
        endpoint = "thread" if record_id is not None else "entity"
        g.reset_url = WebParameters.link(endpoint, origin, record_id=record_id)
        g.smaller_url = WebParameters.link(
            endpoint,
            origin,
            record_id=record_id,
            changes={"page_size": max(1, selection.page_size // 2)},
        )
        data = self.browse.view(
            selection,
            target_after=request.args.get("target_after"),
            target_search=request.args.get("target_search", ""),
        )
        schemas = {(schema.entity, schema.schema_version): schema for schema in data.page.schemas}
        configured = self.application.entities.get(entity)
        cards = [
            self.cards.build(
                value,
                schemas[(value.record.entity, value.record.schema_version)],
                configured.presentation if configured else None,
                origin,
                selection.focus,
                target_name=data.target_names.get(value.record.target),
            )
            for value in data.page.records
        ]
        if cards:
            g.detail_url = cards[0].detail_url
        return render_template(
            "entity.html",
            title=configured.display_name if configured else entity,
            entity=entity,
            origin=origin,
            data=data,
            cards=cards,
            blocks=CardLayout.blocks(cards, origin.view == "nested" or record_id is not None),
            time=self.cards.time,
            date_value=WebParameters.date_value,
            tabs=[
                (tab, WebParameters.link("entity", origin, entity=tab.name)) for tab in data.tabs
            ],
            filters=WebParameters.filters(origin),
            nested_url=WebParameters.link("entity", origin, changes={"view": "nested"}),
            chronological_url=WebParameters.link(
                "entity", origin, changes={"view": "chronological"}
            ),
            analytics_url=WebParameters.analytics_link(WebParameters.analytics_from_browse(origin)),
            reset_url=g.reset_url,
            next_url=(
                WebParameters.link(
                    endpoint, origin, record_id=record_id, changes={"cursor": data.page.next_cursor}
                )
                if data.page.next_cursor
                else None
            ),
            target_next=(
                WebParameters.link(
                    "entity",
                    origin,
                    changes={
                        "target_after": data.targets.next_after,
                        "target_search": request.args.get("target_search", ""),
                    },
                )
                if data.targets.next_after
                else None
            ),
            target_search=request.args.get("target_search", ""),
            is_thread=record_id is not None,
            back_url=WebParameters.link("entity", origin),
        )

    def thread(self, entity: str, record_id: int) -> str:
        """Locate a focused descendant server-side and retain the original browse filters."""
        return self.records(entity, record_id)

    def entity_analytics(self, entity: str) -> Response:
        """Resolve entity shortcuts to the single dashboard with its filter applied."""
        origin = WebParameters.analytics(entity, request.args)
        origin.entity = entity
        return redirect(WebParameters.analytics_link(origin))

    def analytics(self) -> str:
        """Render coherent aggregates, accessible tables and numeric SVG without client scripting."""
        g.reset_url = url_for("analytics")
        g.analytics_filters = {"time_field": "source_posted"}
        origin = WebParameters.analytics(None, request.args)
        entity = origin.entity
        g.analytics_filters = WebParameters.analytics_filters(origin)
        g.reset_url = WebParameters.analytics_link(origin)
        data = self.application.analytics.view(
            origin,
            feed_cursor=request.args.get("feed_cursor") or None,
            target_after=request.args.get("target_after"),
            target_search=request.args.get("target_search", ""),
        )
        configured = self.application.entities.get(entity or "")
        result = data.dashboard
        return render_template(
            "analytics.html",
            title=configured.display_name if configured else (entity or "All entities"),
            entity=entity,
            origin=origin,
            data=data,
            result=result,
            is_analytics=True,
            filters=WebParameters.analytics_filters(origin),
            time=Charts.time,
            date_value=WebParameters.date_value,
            time_label=Charts.TIME_LABELS[origin.time_field],
            activity=Charts.activity(result),
            bars=Charts.distribution(result.discussion) if result.discussion else [],
            tabs=[
                (tab, WebParameters.analytics_link(origin, entity=tab.name)) for tab in data.tabs
            ],
            back_url=(
                WebParameters.link(
                    "entity", origin.selection().model_copy(update={"view": "nested"})
                )
                if entity
                else url_for("index")
            ),
            reset_url=g.reset_url,
            next_feed_url=(
                WebParameters.analytics_link(
                    origin, changes={"feed_cursor": result.next_feed_cursor}
                )
                if result.next_feed_cursor
                else None
            ),
            target_search=request.args.get("target_search", ""),
            target_next=(
                WebParameters.analytics_link(
                    origin,
                    changes={
                        "target_after": data.targets.next_after,
                        "target_search": request.args.get("target_search", ""),
                    },
                )
                if data.targets.next_after
                else None
            ),
        )

    def record_detail(self, entity: str, record_id: int) -> str:
        """Show full escaped content when bounded, otherwise offer complete JSON inspection."""
        WebParameters.validate(request.args, set())
        g.reset_url = url_for("entity", entity=entity)
        detail = self.browse.detail(entity, record_id)
        g.detail_url = url_for("record_data", entity=entity, record_id=record_id)
        configured = self.application.entities.get(entity)
        origin = BrowseRequest(entity=entity)
        card = self.cards.build(
            BrowseRecord(record=detail.record, is_match=True, group_id=record_id),
            detail.schema_context,
            configured.presentation if configured else None,
            origin,
            target_name=detail.target_name,
        )
        raw = RecordInspection.preview(detail, self.application.settings.max_response_bytes // 2)
        return render_template(
            "record.html",
            title=f"Record {record_id}",
            card=card,
            raw=raw,
            data_url=g.detail_url,
            back_url=g.reset_url,
        )

    def record_data(self, entity: str, record_id: int) -> FlaskResponse:
        """Stream complete committed JSON after closing the read snapshot and ORM session."""
        WebParameters.validate(request.args, set())
        detail = self.browse.detail(entity, record_id)
        return FlaskResponse(
            RecordInspection.chunks(detail),
            mimetype="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="audre-record-{record_id}.json"'
            },
        )
