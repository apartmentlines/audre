"""Prepare only selected profile plans and read committed tracking before worker execution."""

from __future__ import annotations

from dataclasses import dataclass, replace

from audre.config.entities import EntityLoader, IdentityResolver, PayloadValidator
from audre.config.loader import ConfigurationLoader
from audre.config.runtime import RunOverrides
from audre.domain.contracts import Entity, Profile
from audre.domain.retrieval import FeedTracking
from audre.domain.errors import ConfigurationError
from audre.domain.interfaces import Site
from audre.domain.registry import Registry
from audre.models.service import ModelService
from audre.plans.pipeline import Pipeline, PreparedPlan
from audre.plans.steps import CollectedRecords, CollectSiteStep
from audre.storage.database import Database
from audre.storage.tables import EntitySchemaRow
from audre.storage.tracking import CollectionTracking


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
        self.configuration: ConfigurationLoader = configuration
        self.entities: EntityLoader = entities
        self.identities: IdentityResolver = identities
        self.sites: Registry[Site] = sites
        self.pipeline: Pipeline = pipeline
        self.models: ModelService = models
        self.database: Database = database

    def prepare(self, name: str, overrides: RunOverrides) -> PreparedProfile:
        """Reject overlaps, empty selected targets and invalid publication contracts."""
        profile = overrides.apply(self.configuration.profile(name))
        if not profile.plans:
            raise ConfigurationError("Selected profile has no plans")
        selected = overrides.select_targets(
            [self.configuration.plan(name) for name in profile.plans]
        )
        profile = profile.model_copy(update={"plans": [plan.name for plan in selected]})
        plans: list[PreparedPlan] = []
        entities: dict[str, Entity] = {}
        owned: set[str] = set()
        for plan in selected:
            name = plan.name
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
            self.collection_entities(prepared, entities)
            prepared = self.target_executions(prepared)
            plans.append(prepared)
        self.schemas(entities)
        return PreparedProfile(profile, tuple(plans), entities)

    def target_executions(self, prepared: PreparedPlan) -> PreparedPlan:
        """Validate each complete target pipeline before opening any source browser."""
        collectors = [
            operation
            for step in prepared.steps
            for operation in [
                step.registration.implementation,
                *[
                    self.pipeline.library.tools.resolve(name).implementation
                    for name in step.definition.tools
                ],
            ]
            if isinstance(operation, CollectSiteStep)
        ]
        if not collectors:
            return prepared
        if not prepared.plan.targets:
            raise ConfigurationError("A collection plan requires at least one target")
        executions: list[PreparedPlan] = []
        for target in prepared.plan.targets:
            scoped = prepared.plan.model_copy(deep=True, update={"targets": [target]})
            try:
                executions.append(self.pipeline.prepare(scoped, self.models))
            except ConfigurationError as exc:
                raise ConfigurationError(
                    f"Plan {prepared.plan.name}: each target must execute independently; "
                    + f"use $plan.targets for collection inputs. {exc}"
                ) from exc
        return replace(prepared, target_executions=tuple(executions))

    def collection_entities(self, prepared: PreparedPlan, entities: dict[str, Entity]) -> None:
        """Validate source collection identity contracts before opening browser profiles."""
        selected: set[tuple[str, str]] = set()
        for step in prepared.steps:
            operation = step.registration.implementation
            tools = [
                self.pipeline.library.tools.resolve(name).implementation
                for name in step.definition.tools
            ]
            for collector in [operation, *tools]:
                if not isinstance(collector, CollectSiteStep):
                    continue
                entity = step.definition.inputs.get("entity")
                selected.update(
                    (collector.site.name, name)
                    for name in (
                        [entity]
                        if isinstance(entity, str) and entity in entities
                        else prepared.plan.entities
                    )
                )
        for site, name in sorted(selected):
            self.sites.resolve(site).validate_entity(entities[name], self.identities)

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
    """Copy verified per-feed coverage without keeping transactions open during browsing."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database

    def read(self, prepared: PreparedPlan) -> dict[tuple[str, str, str], dict[str, FeedTracking]]:
        """Close the snapshot before any navigation, model request or retry wait."""
        return CollectionTracking(self.database).snapshot(
            prepared.plan.entities, prepared.plan.sites
        )
