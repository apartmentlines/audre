"""Render optional relevance search with safe excerpts and exact focused record links."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlencode

from flask import render_template, request, url_for
from pydantic import ValidationError

from audre.domain.browse import BrowseError
from audre.domain.errors import AudreError
from audre.search.contracts import SearchQuery, SearchResult
from audre.web.parameters import WebParameters

if TYPE_CHECKING:
    from audre.web.app import WebApplication


class SearchRoutes:
    """Keep all backend credentials and index operations out of browser-facing code."""

    def __init__(self, application: WebApplication) -> None:
        self.application = application
        if application.search is not None and application.search.backend.enabled:
            application.app.add_url_rule("/search", "search", self.search)

    def search(self) -> str:
        """Validate GET filters and link to a focused thread page containing the exact match."""
        raw = WebParameters.validate(
            request.args,
            {
                "text",
                "entity",
                "target",
                "kind",
                "time_field",
                "since",
                "until",
                "offset",
                "page_size",
            },
        )
        values: dict[str, object] = {
            "page_size": min(100, self.application.settings.page_size),
            "max_response_bytes": self.application.settings.max_response_bytes,
            "max_response_records": self.application.settings.max_context_records,
        }
        for key in ("text", "time_field", "offset", "page_size"):
            if raw.get(key):
                values[key] = raw[key]
        for key in ("since", "until"):
            if raw.get(key):
                try:
                    values[key] = WebParameters.instant(raw[key])
                except ValueError:
                    raise BrowseError("Use valid UTC dates for search") from None
        if raw.get("entity"):
            values["entities"] = [raw["entity"]]
        if raw.get("target"):
            if not raw.get("entity"):
                raise BrowseError("Choose an entity when filtering by target")
            values["targets"] = [{"entity": raw["entity"], "target": raw["target"]}]
        if raw.get("kind"):
            values["kinds"] = [raw["kind"]]
        try:
            query = SearchQuery.model_validate(values)
        except ValidationError:
            raise BrowseError(
                "Invalid search filters; use increasing dates and a page size from 1 to 100"
            ) from None
        service = self.application.search
        assert service is not None
        result = SearchResult(availability="available")
        if "text" in raw:
            try:
                result = service.reader.query(query)
            except AudreError:
                raise BrowseError(
                    "Search response exceeds its bounds; narrow the filters or reduce page size",
                    "limit",
                ) from None
        links = {
            hit.record_id: url_for(
                "thread", entity=hit.entity, record_id=hit.record_id, focus=hit.record_id
            )
            + f"#record-{hit.record_id}"
            for hit in result.hits
        }
        following = None
        if result.next_offset is not None:
            following = (
                url_for("search") + "?" + urlencode(raw | {"offset": str(result.next_offset)})
            )
        return render_template(
            "search.html",
            title="Search collected data",
            result=result,
            filters=raw,
            links=links,
            following=following,
            searched="text" in raw,
            page_size=query.page_size,
        )
