"""Register analytics providers independently from presentation implementations."""

from __future__ import annotations

from audre.analytics.contracts import AnalyticsProvider
from audre.domain.registry import Registry


class AnalyticsRegistry(Registry[AnalyticsProvider]):
    """Own explicit named classification providers for one application."""

    def __init__(self) -> None:
        super().__init__("analytics provider")
