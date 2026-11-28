"""Prepare only selected profile plans and read committed tracking before worker execution."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select, func

from audre.config.entities import EntityLoader, IdentityResolver, PayloadValidator
from audre.config.loader import ConfigurationLoader
from audre.config.runtime import RunOverrides
from audre.domain.contracts import Entity, Profile, TrackingWindow
from audre.domain.errors import ConfigurationError
from audre.domain.interfaces import Site
from audre.domain.registry import Registry
from audre.models.service import ModelService
from audre.plans.pipeline import Pipeline, PreparedPlan
from audre.plans.steps import CollectedRecords
from audre.storage.database import Database
from audre.storage.publication import Publisher
from audre.storage.tables import EntitySchemaRow, RecordRow, TargetResolutionRow


@dataclass(frozen=True)
class PreparedProfile:
    """Hold resolved immutable invocation choices without browser or ORM handles."""

    profile: Profile
    plans: tuple[PreparedPlan, ...]
    entities: dict[str, Entity]


class Preflight:
    """Validate selected references and capabilities before launching any work."""

    def __init__(
        self,
        configuration: ConfigurationLoader,
        entities: EntityLoader,
        identities: IdentityResolver,
        sites: Registry[Site],
        pipeline: Pipeline,
        models: ModelService,
        database: Database,
    ) -> None:
        self.configuration = configuration
        self.entities = entities
        self.identities = identities
        self.sites = sites
        self.pipeline = pipeline
        self.models = models
        self.database = database

    def prepare(self, name: str, overrides: RunOverrides) -> PreparedProfile:
        """Reject overlaps, empty selected targets and invalid publication contracts."""
        profile = overrides.apply(self.configuration.profile(name))
        if not profile.plans:
            raise ConfigurationError("Selected profile has no plans")
        plans: list[PreparedPlan] = []
        entities: dict[str, Entity] = {}
        owned: set[str] = set()
        for name in profile.plans:
            plan = self.configuration.plan(name)
            if plan.requires_targets and not plan.targets:
                raise ConfigurationError(
                    f"{self.configuration.path('plans', name)}: targets: configure at least one target"
                )
            if profile.execution_mode == "parallel" and owned.intersection(plan.sites):
                raise ConfigurationError("Parallel plans must declare disjoint site sets")
            owned.update(plan.sites)
            for site in plan.sites:
                self.sites.resolve(site)
            for entity_name in plan.entities:
                entity = entities.setdefault(entity_name, self.entities.load(entity_name))
                if entity.identity.rule:
                    self.identities.rules.resolve(entity.identity.rule)
            try:
                prepared = self.pipeline.prepare(plan, self.models)
            except ConfigurationError as exc:
                raise ConfigurationError(
                    f"{self.configuration.path('plans', name)}: steps: {exc}"
                ) from exc
            if (
                plan.entities
                and prepared.steps[-1].registration.implementation.output_type
                is not CollectedRecords
            ):
                raise ConfigurationError(
                    "A publishing plan must finish with the collected_records contract"
                )
            plans.append(prepared)
        self.schemas(entities)
        return PreparedProfile(profile, tuple(plans), entities)

    def schemas(self, entities: dict[str, Entity]) -> None:
        """Compare published schema meanings in a short read without registering new versions."""
        with self.database.read() as session:
            for entity in entities.values():
                row = session.get(EntitySchemaRow, (entity.name, entity.schema_version))
                if row is not None and row.definition != PayloadValidator(entity).metadata():
                    raise ConfigurationError(
                        f"Entity {entity.name}: published schema changed; use a new schema_version"
                    )


class TrackingReader:
    """Copy finite post windows from committed data; never infer complete source coverage."""

    def __init__(self, database: Database, sites: Registry[Site]) -> None:
        self.database = database
        self.sites = sites

    def read(self, prepared: PreparedPlan) -> dict[tuple[str, str], TrackingWindow]:
        """Close the snapshot before any navigation, model request or retry wait."""
        windows: dict[tuple[str, str], TrackingWindow] = {}
        plan = prepared.plan
        with self.database.read() as session:
            for entity in plan.entities:
                for requested in plan.targets:
                    alias = session.get(TargetResolutionRow, (entity, Publisher.digest(requested)))
                    if alias is not None and alias.requested != requested:
                        raise ConfigurationError("Target resolution digest collision")
                    targets = {alias.resolved} if alias else self.candidates(requested, plan.sites)
                    scope = (
                        RecordRow.entity == entity,
                        RecordRow.target.in_(targets),
                        RecordRow.parent_id.is_(None),
                    )
                    newest = session.scalar(
                        select(func.max(RecordRow.source_posted_at)).where(*scope)
                    )
                    urls = session.scalars(
                        select(RecordRow.source_url)
                        .where(*scope, RecordRow.source_url.is_not(None))
                        .order_by(RecordRow.source_posted_at.desc(), RecordRow.id.desc())
                        .limit(100)
                    ).all()
                    windows[(entity, requested)] = TrackingWindow(
                        since=newest, revisit_urls=[url for url in urls if url]
                    )
        return windows

    def candidates(self, requested: str, sites: list[str]) -> set[str]:
        """Normalize target syntax through site-owned policies, preserving custom generic targets."""
        targets = {requested}
        for name in sites:
            try:
                targets.add(self.sites.resolve(name).canonical_target(requested))
            except ConfigurationError:
                continue
        return targets
