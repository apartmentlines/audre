"""Compose injected read services and safe server-rendered HTTP boundaries."""

from __future__ import annotations

from collections.abc import Mapping
import logging

from flask import Flask, Response, g, render_template, request, url_for
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from audre.analytics.classification import Classification, ClassificationService
from audre.analytics.service import AnalyticsService
from audre.branding import Branding
from audre.config.settings import WebSettings
from audre.domain.browse import BrowseError
from audre.domain.contracts import Entity, StoredRecord
from audre.presentation.contracts import SchemaContext
from audre.presentation.registry import PresentationRegistry
from audre.presentation.service import PresentationService
from audre.storage.browse import BrowseQueries
from audre.storage.database import Database
from audre.web.address import WebAddress
from audre.search.service import SearchService

logger = logging.getLogger(__name__)


class WebApplication:
    """Own service composition; templates receive detached values and never query storage."""

    def __init__(
        self,
        database: Database,
        entities: Mapping[str, Entity],
        settings: WebSettings | None = None,
        registry: PresentationRegistry | None = None,
        search: SearchService | None = None,
    ) -> None:
        self.settings: WebSettings = (settings or WebSettings()).model_copy(deep=True)
        self.search: SearchService | None = search
        self.address: WebAddress = WebAddress.resolve(self.settings)
        self.entities: dict[str, Entity] = {
            name: entity.model_copy(deep=True) for name, entity in entities.items()
        }
        self.registry: PresentationRegistry = (
            registry if registry is not None else PresentationRegistry.builtins()
        )
        self.registry.adapters.resolve("generic")
        for entity in self.entities.values():
            self.registry.selections(entity.presentation)
        self.presentation: PresentationService = PresentationService(self.registry)
        classification = ClassificationService(self.registry)

        def classify(record: StoredRecord, schema: SchemaContext) -> Classification:
            """Select operational binding above the generic storage layer."""
            entity = self.entities.get(record.entity)
            return classification.classify(record, schema, entity.presentation if entity else None)

        self.browse: BrowseQueries = BrowseQueries(
            database, self.entities, classify, max_context_records=self.settings.max_context_records
        )
        self.analytics: AnalyticsService = AnalyticsService(database, self.entities, self.registry)
        self.app: Flask = Flask(__name__)
        self.app.register_blueprint(Branding.blueprint())
        self.app.config.update(DEBUG=False, TESTING=False, MAX_CONTENT_LENGTH=65536)
        self.app.extensions["audre"] = self
        self.app.context_processor(
            lambda: {"search_enabled": bool(self.search and self.search.backend.enabled)}
        )
        self.app.before_request(self.request_boundary)
        self.app.after_request(self.response_boundary)
        self.app.register_error_handler(BrowseError, self.browse_error)
        self.app.register_error_handler(SQLAlchemyError, self.database_error)
        self.app.register_error_handler(HTTPException, self.http_error)
        self.app.register_error_handler(Exception, self.unexpected_error)
        from audre.web.routes import WebRoutes

        self.routes: WebRoutes = WebRoutes(self)

    def request_boundary(self) -> None:
        """Validate transport before reading data; never honor proxy or arbitrary redirect headers."""
        self.address.validate(request.host, request.headers.get("Origin"))
        if request.method not in {"GET", "HEAD"}:
            from werkzeug.exceptions import MethodNotAllowed

            raise MethodNotAllowed(valid_methods=["GET", "HEAD"])

    def response_boundary(self, response: Response) -> Response:
        """Bound HTML and apply headers to success and error responses alike."""
        if response.mimetype == "text/html" and not response.is_streamed:
            if len(response.get_data()) > self.settings.max_response_bytes:
                response = self.error(
                    (
                        "This page exceeds the display limit. Choose coarser time buckets or a narrower date interval."
                        if getattr(g, "analytics_filters", None) is not None
                        else "This page exceeds the display limit. Reduce page size or inspect a record directly."
                    ),
                    413,
                )
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    def error(self, message: str, status: int) -> Response:
        """Render safe navigation without echoing rejected input, paths or raw exceptions."""
        content = render_template(
            "error.html",
            title="Unable to display this view",
            message=message,
            reset_url=getattr(g, "reset_url", "/"),
            smaller_url=getattr(g, "smaller_url", None),
            detail_url=getattr(g, "detail_url", None),
            analytics_filters=getattr(g, "analytics_filters", None),
        )
        return self.app.response_class(content, status=status)

    def browse_error(self, error: BrowseError) -> Response:
        """Map typed query outcomes to actionable HTTP errors."""
        if error.record_id is not None and request.view_args and "entity" in request.view_args:
            g.detail_url = url_for(
                "record_detail", entity=request.view_args["entity"], record_id=error.record_id
            )
        return self.error(
            str(error),
            {"invalid": 400, "stale": 409, "missing": 404, "limit": 422, "corrupt": 503}[
                error.kind
            ],
        )

    def database_error(self, error: SQLAlchemyError) -> Response:
        """Treat unavailable storage as an error without exposing SQL or database URLs."""
        del error
        logger.warning("Web database read unavailable")
        return self.error("Stored data is temporarily unavailable. Retry this view.", 503)

    def http_error(self, error: HTTPException) -> Response:
        """Keep framework errors styled and independent of user-controlled descriptions."""
        return self.error("This page or request is not available.", error.code or 500)

    def unexpected_error(self, error: Exception) -> Response:
        """Sanitize unexpected failures without enabling the interactive debugger."""
        del error
        logger.error("Web request failed")
        return self.error(
            "Unable to display stored data. Check local diagnostic logs and retry.", 500
        )


def create_app(
    database: Database,
    entities: Mapping[str, Entity],
    settings: WebSettings | None = None,
    registry: PresentationRegistry | None = None,
    *,
    search: SearchService | None = None,
) -> Flask:
    """Create an injectable local reader without starting a listener or collection services."""
    return WebApplication(database, entities, settings, registry, search).app
