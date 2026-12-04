"""Validate ordinary GET forms and build local navigation from typed values only."""

from __future__ import annotations

from datetime import UTC, date, datetime
import re
from urllib.parse import urlencode

from flask import url_for
from pydantic import ValidationError
from werkzeug.datastructures import MultiDict

from audre.domain.browse import BrowseError, BrowseRequest
from audre.analytics.contracts import AnalyticsRequest


class WebParameters:
    """Keep rejected inputs out of logs, error messages and redirect destinations."""

    FILTERS: set[str] = {"target", "time_field", "since", "until", "order", "page_size", "view"}
    ANALYTICS_FILTERS: set[str] = {"entity", "target", "time_field", "since", "until", "bucket"}

    @classmethod
    def analytics(cls, entity: str | None, values: MultiDict[str, str]) -> AnalyticsRequest:
        """Accept only dashboard filters and bounded feed/target navigation parameters."""
        raw = cls.validate(
            values, cls.ANALYTICS_FILTERS | {"feed_cursor", "target_after", "target_search"}
        )
        try:
            filters: dict[str, object] = {"entity": entity}
            for key in cls.ANALYTICS_FILTERS:
                value = raw.get(key)
                if value:
                    filters[key] = cls.instant(value) if key in {"since", "until"} else value
            return AnalyticsRequest.model_validate(filters)
        except (ValueError, ValidationError) as exc:
            raise BrowseError(
                "Invalid analytics filters. Use UTC dates in increasing order and day, week or month buckets."
            ) from exc

    @classmethod
    def analytics_filters(cls, origin: AnalyticsRequest) -> dict[str, str | int]:
        """Retain typed analytics choices, excluding cursors and browse-only controls."""
        return {
            key: value
            for key, value in origin.model_dump(mode="json", exclude_none=True).items()
            if key in cls.ANALYTICS_FILTERS
        }

    @classmethod
    def analytics_link(
        cls,
        origin: AnalyticsRequest,
        *,
        entity: str | None = None,
        changes: dict[str, str | int | None] | None = None,
    ) -> str:
        """Switch entity or filters using fresh local dashboard URLs."""
        values = cls.analytics_filters(origin)
        if entity is not None and entity != origin.entity:
            values.pop("target", None)
        for key, value in (changes or {}).items():
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        if entity is not None:
            values["entity"] = entity
        return url_for("analytics") + "?" + urlencode(values)

    @staticmethod
    def analytics_from_browse(origin: BrowseRequest) -> AnalyticsRequest:
        """Preserve only meaningful record-view selections when entering the dashboard."""
        return AnalyticsRequest(
            entity=origin.entity,
            target=origin.target,
            time_field=origin.time_field,
            since=origin.since,
            until=origin.until,
        )

    @staticmethod
    def validate(values: MultiDict[str, str], allowed: set[str]) -> dict[str, str]:
        """Reject unknown, repeated and oversized query parameters."""
        if set(values) - allowed or any(
            len(values.getlist(key)) != 1 or len(values[key]) > 4096 for key in values
        ):
            raise BrowseError("Invalid filters. Reset this view and choose valid filters.")
        return dict(values)

    @staticmethod
    def instant(value: str) -> datetime:
        """Interpret form dates at UTC midnight; require a timezone for timestamp URLs."""
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.combine(date.fromisoformat(value), datetime.min.time(), UTC)
        result = datetime.fromisoformat(value)
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError("timezone required")
        return result.astimezone(UTC)

    @staticmethod
    def date_value(value: datetime | None) -> str:
        """Keep exact URL instants editable without silently rounding them to form dates."""
        if value is None:
            return ""
        if (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0):
            return value.date().isoformat()
        return value.isoformat().replace("+00:00", "Z")

    @classmethod
    def browse(
        cls, entity: str, values: MultiDict[str, str], page_size: int, thread_id: int | None = None
    ) -> tuple[BrowseRequest, BrowseRequest]:
        """Separate a thread's unrestricted membership from its originating browse filters."""
        allowed = cls.FILTERS | {"cursor", "target_after", "target_search"}
        if thread_id is not None:
            allowed |= {"focus"}
        raw = cls.validate(values, allowed)
        try:
            filters: dict[str, object] = {"entity": entity, "page_size": page_size}
            for key in cls.FILTERS:
                value = raw.get(key)
                if value:
                    filters[key] = (
                        cls.instant(value)
                        if key in {"since", "until"}
                        else int(value) if key == "page_size" else value
                    )
            origin = BrowseRequest.model_validate(filters)
            if origin.view == "thread":
                raise ValueError("view must be nested or chronological")
            selection = origin.model_dump()
            selection["cursor"] = raw.get("cursor") or None
            if thread_id is not None:
                selection.update(
                    view="thread",
                    thread_id=thread_id,
                    since=None,
                    until=None,
                    focus=int(raw["focus"]) if raw.get("focus") else None,
                )
            return BrowseRequest.model_validate(selection), origin
        except (ValueError, ValidationError) as exc:
            raise BrowseError(
                "Invalid filters. Use UTC dates, a positive page size up to 200, and an increasing date interval."
            ) from exc

    @staticmethod
    def filters(request: BrowseRequest) -> dict[str, str | int]:
        """Serialize typed state without carrying a stale cursor or arbitrary redirect URL."""
        result: dict[str, str | int] = {
            "time_field": request.time_field,
            "order": request.order,
            "page_size": request.page_size,
            "view": request.view,
        }
        if request.target is not None:
            result["target"] = request.target
        for key, value in (("since", request.since), ("until", request.until)):
            if value is not None:
                result[key] = value.isoformat().replace("+00:00", "Z")
        return result

    @classmethod
    def link(
        cls,
        endpoint: str,
        origin: BrowseRequest,
        *,
        record_id: int | None = None,
        entity: str | None = None,
        changes: dict[str, str | int | None] | None = None,
    ) -> str:
        """Build only application-local routes, preserving validated and applicable filters."""
        values = cls.filters(origin)
        if entity is not None and entity != origin.entity:
            values.pop("target", None)
        for key, value in (changes or {}).items():
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        path = url_for(endpoint, entity=entity or origin.entity, record_id=record_id)
        return f"{path}?{urlencode(values)}" if values else path
