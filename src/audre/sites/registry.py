"""Register the two built-in sites without implicit plugin discovery."""

from __future__ import annotations

from audre.domain.interfaces import Site
from audre.domain.registry import Registry
from audre.sites.facebook import Facebook
from audre.sites.reddit import Reddit


class Sites:
    """Build the explicit site registry used by login and later collection workers."""

    @staticmethod
    def builtins() -> Registry[Site]:
        """Return fresh website modules for an invocation."""
        registry = Registry[Site]("site")
        registry.register("facebook", Facebook())
        registry.register("reddit", Reddit())
        return registry
