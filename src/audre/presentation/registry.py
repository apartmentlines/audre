"""Compose display and independent analytics defaults through explicit registration."""

from __future__ import annotations

from audre.analytics.registry import AnalyticsRegistry
from audre.domain.contracts import Contract, Name
from audre.domain.contracts import PresentationBinding
from audre.domain.registry import Registry
from audre.presentation.contracts import PresentationAdapter


class SiteDefaults(Contract):
    """Bind a logical site to separately registered capabilities."""

    adapter: Name
    analytics: Name | None = None


class PresentationRegistry:
    """Injectable composition with no collection-site imports or dynamic loading."""

    def __init__(self, analytics: AnalyticsRegistry | None = None) -> None:
        self.adapters: Registry[PresentationAdapter] = Registry[PresentationAdapter](
            "presentation adapter"
        )
        self.analytics: AnalyticsRegistry = (
            analytics if analytics is not None else AnalyticsRegistry()
        )
        self.sites: Registry[SiteDefaults] = Registry[SiteDefaults]("presentation site")
        self.entity_sites: dict[str, str] = {}

    def register_site(self, name: str, adapter: str, analytics: str | None = None) -> None:
        """Register a site only after its named implementations exist."""
        self.adapters.resolve(adapter)
        if analytics is not None:
            self.analytics.resolve(analytics)
        self.sites.register(name, SiteDefaults(adapter=adapter, analytics=analytics))

    def selections(
        self, binding: PresentationBinding | None, entity: str | None = None
    ) -> tuple[str, str | None]:
        """Resolve explicit overrides, configured site defaults, then generic display."""
        binding = binding or PresentationBinding()
        site_name = binding.site or self.entity_sites.get(entity or "")
        site = self.sites.resolve(site_name) if site_name else None
        adapter = binding.adapter or (site.adapter if site else "generic")
        analytics = binding.analytics or (site.analytics if site else None)
        self.adapters.resolve(adapter)
        if analytics:
            self.analytics.resolve(analytics)
        return adapter, analytics

    @classmethod
    def builtins(cls) -> PresentationRegistry:
        """Compose pure built-ins without importing collection implementations."""
        from audre.analytics.discussion import DiscussionProvider
        from audre.presentation.discussion import DiscussionAdapter
        from audre.presentation.generic import GenericAdapter

        registry = cls()
        registry.adapters.register("generic", GenericAdapter())
        for name, version in (("facebook", ("2", "3")), ("reddit", ("2",))):
            registry.adapters.register(name, DiscussionAdapter(name, version))
            registry.analytics.register(name, DiscussionProvider(name, version))
            registry.register_site(name, name, name)
        registry.entity_sites.update(facebook_groups="facebook", reddit_subreddits="reddit")
        return registry
