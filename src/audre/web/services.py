"""Describe the injected read services available to HTTP route handlers."""

from __future__ import annotations

from typing import Protocol

from flask import Flask

from audre.analytics.service import AnalyticsService
from audre.config.settings import WebSettings
from audre.domain.contracts import Entity
from audre.presentation.service import PresentationService
from audre.search.service import SearchService
from audre.storage.browse import BrowseQueries


class WebServices(Protocol):
    """Keep route handlers independent of application construction."""

    app: Flask
    settings: WebSettings
    entities: dict[str, Entity]
    browse: BrowseQueries
    analytics: AnalyticsService
    presentation: PresentationService
    search: SearchService | None
