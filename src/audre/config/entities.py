"""Resolve single-parent entity metadata and validate payloads without defaults."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Self

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import Field, JsonValue, model_validator

from audre.config.loader import ConfigurationLoader
from audre.domain.contracts import (
    Contract,
    Entity,
    IdentityDefinition,
    JsonObject,
    Name,
    Nonempty,
    PresentationBinding,
)
from audre.domain.errors import ConfigurationError
from audre.domain.registry import Registry


class EntityDefinition(Contract):
    """Raw metadata retaining explicit child fields before inheritance."""

    name: Name
    display_name: Nonempty | None = None
    parent: Name | None = None
    schema_version: Nonempty | None = None
    payload_schema: JsonObject | None = None
    schema_ref: Name | None = None
    field_descriptions: dict[str, str] = Field(default_factory=dict)
    identity: IdentityDefinition | None = None
    mappings: dict[str, str] = Field(default_factory=dict)
    tracking_policy: str | None = None
    base_url: str | None = None
    presentation: PresentationBinding | None = None
    clear: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_schema_and_clears(self) -> Self:
        """Reject ambiguous schema selection and conflicting clear instructions."""
        if self.payload_schema is not None and self.schema_ref is not None:
            raise ValueError("choose payload_schema or schema_ref, not both")
        allowed = {"base_url", "field_descriptions", "mappings", "presentation"}
        if set(self.clear) - allowed:
            raise ValueError(
                "clear permits only base_url, field_descriptions, mappings, presentation"
            )
        if set(self.clear) & self.model_fields_set:
            raise ValueError("cannot both clear and set the same field")
        if len(self.clear) != len(set(self.clear)):
            raise ValueError("clear entries must be unique")
        return self


class EntityLoader:
    """Resolve definitions afresh so edited parents cannot leave stale metadata."""

    def __init__(self, config_dir: Path, schemas: Registry[JsonObject] | None = None) -> None:
        self.configuration: ConfigurationLoader = ConfigurationLoader(config_dir)
        self.schemas: Registry[JsonObject] = schemas or Registry[JsonObject]("payload schema")

    def load(self, name: str) -> Entity:
        """Resolve and validate metadata without merging entity identity namespaces."""
        values = self._resolve(name, ())
        path = self.configuration.path("entities", name)
        entity = self.configuration.toml.validate(path, Entity, values)
        PayloadValidator(entity)
        return entity

    def _resolve(self, name: str, ancestors: tuple[str, ...]) -> dict[str, object]:
        """Merge named metadata, replacing schema and complete identity rules."""
        if name in ancestors:
            raise ConfigurationError(f"Entity inheritance cycle: {' -> '.join((*ancestors, name))}")
        path = self.configuration.path("entities", name)
        definition = self.configuration.toml.load(path, EntityDefinition)
        self.configuration.check_identity(path, name, definition.name)
        result = (
            self._resolve(definition.parent, (*ancestors, name))
            if definition.parent is not None
            else {}
        )
        for field in definition.clear:
            result.pop(field, None)
        child = definition.model_dump(exclude_unset=True, exclude={"clear", "schema_ref"})
        for field in ("field_descriptions", "mappings"):
            if field in child:
                inherited = result.get(field, {})
                if not isinstance(inherited, dict):
                    raise ConfigurationError(f"{path}: {field} must be a mapping")
                child[field] = inherited | child[field]
        result.update(child)
        if definition.schema_ref is not None:
            result["payload_schema"] = copy.deepcopy(self.schemas.resolve(definition.schema_ref))
        result["name"] = name
        result["parent"] = definition.parent
        return result


class PayloadValidator:
    """Use JSON Schema 2020-12; validate merged updates without filling defaults."""

    def __init__(self, entity: Entity) -> None:
        self.entity: Entity = entity
        self._check_local_references(entity.payload_schema)
        try:
            Draft202012Validator.check_schema(entity.payload_schema)
        except SchemaError as exc:
            raise ConfigurationError(f"Entity {entity.name}: invalid payload_schema") from exc
        self.validator: Draft202012Validator = Draft202012Validator(entity.payload_schema)

    def _check_local_references(self, value: JsonValue) -> None:
        """Keep schema validation offline; registered references resolve beforehand."""
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"$ref", "$dynamicRef"} and (
                    not isinstance(child, str) or not child.startswith("#")
                ):
                    raise ConfigurationError("Payload schema references must be document-local")
                self._check_local_references(child)
        elif isinstance(value, list):
            for child in value:
                self._check_local_references(child)

    def create(self, payload: JsonObject) -> JsonObject:
        """Validate new values, preserving absent optional fields and explicit null.

        :raises ConfigurationError: If the payload fails the entity's schema.
        """
        errors = sorted(
            self.validator.iter_errors(payload), key=lambda item: list(map(str, item.path))
        )
        if errors:
            locations = ", ".join(
                ".".join(str(part) for part in error.path) or "<payload>" for error in errors
            )
            raise ConfigurationError(
                f"Entity {self.entity.name}: invalid payload fields: {locations}"
            )
        return copy.deepcopy(payload)

    def update(self, existing: JsonObject, observed: JsonObject) -> JsonObject:
        """Merge observed fields into current values and validate the full result.

        Objects merge recursively, except an explicit empty object clears that
        object. Arrays/scalars/null replace. Omitted fields remain untouched.
        :return: Valid merged values; no defaults or content revisions are created.
        """
        return self.create(self._merge(existing, observed))

    def _merge(self, existing: JsonObject, observed: JsonObject) -> JsonObject:
        """Apply deterministic omission-preserving recursive object semantics."""
        merged = copy.deepcopy(existing)
        for key, value in observed.items():
            prior = merged.get(key)
            if isinstance(prior, dict) and isinstance(value, dict) and value:
                merged[key] = self._merge(prior, value)
            else:
                merged[key] = copy.deepcopy(value)
        return merged

    def metadata(self) -> JsonObject:
        """Return one versioned field definition for top-level query metadata."""
        return {
            "entity": self.entity.name,
            "schema_version": self.entity.schema_version,
            "payload_schema": copy.deepcopy(self.entity.payload_schema),
            "field_descriptions": dict(self.entity.field_descriptions),
        }


type IdentityRule = Callable[[Mapping[str, JsonValue], str], str]


class IdentityResolver:
    """Extract collision-safe source identities within the entity's own namespace."""

    def __init__(self, rules: Registry[IdentityRule] | None = None) -> None:
        self.rules: Registry[IdentityRule] = rules or Registry[IdentityRule]("identity rule")

    def resolve(self, entity: Entity, payload: JsonObject, target: str) -> str:
        """Resolve metadata fields or a registered rule with optional target scope.

        :raises ConfigurationError: When identity fields or rule output are missing.
        """
        definition = entity.identity
        if definition.rule is not None:
            result = self.rules.resolve(definition.rule)(payload, target)
            if not result:
                raise ConfigurationError(
                    f"Entity {entity.name}: identity rule returned an empty value"
                )
            values: list[JsonValue] = [result]
        else:
            values = [self._field(payload, field, entity.name) for field in definition.fields]
        if definition.include_target:
            if not target:
                raise ConfigurationError(f"Entity {entity.name}: identity requires target scope")
            values.insert(0, target)
        return json.dumps(values, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    def _field(self, payload: JsonObject, field: str, entity: str) -> str | int | bool:
        """Extract a dotted scalar field without flattening type or boundary information."""
        value: JsonValue = payload
        for component in field.split("."):
            if not isinstance(value, dict) or component not in value:
                raise ConfigurationError(f"Entity {entity}: missing identity field {field}")
            value = value[component]
        if not isinstance(value, (str, int, bool)) or value == "":
            raise ConfigurationError(f"Entity {entity}: identity field {field} must be a scalar ID")
        return value
