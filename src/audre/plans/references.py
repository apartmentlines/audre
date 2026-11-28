"""Resolve finite plan/step references without evaluating expressions or constructing a workflow graph."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, JsonValue

from audre.domain.contracts import JsonObject, Plan
from audre.domain.errors import ConfigurationError


class References:
    """Use explicit paths into validated outputs and current in-memory loop state."""

    @staticmethod
    def path(value: JsonValue, components: list[str]) -> JsonValue:
        """Read object fields only; missing/skipped output never becomes a silent null."""
        for component in components:
            if not isinstance(value, dict) or component not in value:
                raise ConfigurationError("Step reference points to a missing output field")
            value = value[component]
        return value

    @classmethod
    def resolve(
        cls,
        value: JsonValue,
        plan: Plan,
        outputs: Mapping[str, BaseModel],
        *,
        iteration: int = 1,
        previous: JsonObject | None = None,
    ) -> JsonValue:
        """Substitute complete references while preserving JSON types and literal dollar escapes."""
        if isinstance(value, dict):
            return {
                key: cls.resolve(item, plan, outputs, iteration=iteration, previous=previous)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [
                cls.resolve(item, plan, outputs, iteration=iteration, previous=previous)
                for item in value
            ]
        if not isinstance(value, str) or not value.startswith("$"):
            return value
        if value.startswith("$$"):
            return value[1:]
        parts = value[1:].split(".")
        if parts[0] == "plan":
            allowed: JsonObject = {
                "name": plan.name,
                "targets": list(plan.targets),
                "sites": list(plan.sites),
                "entities": list(plan.entities),
            }
            return cls.path(allowed, parts[1:])
        if parts[0] == "steps" and len(parts) >= 2 and parts[1] in outputs:
            return cls.path(outputs[parts[1]].model_dump(mode="json", by_alias=True), parts[2:])
        if parts[0] == "loop":
            return cls.path({"iteration": iteration, "previous": previous}, parts[1:])
        raise ConfigurationError("Step reference is undefined or its producer was skipped")

    @classmethod
    def validate(
        cls, value: JsonValue, prior: Mapping[str, type[BaseModel]], *, loop: bool
    ) -> None:
        """Reject forward/undefined references and known missing fields before any execution."""
        if isinstance(value, dict):
            for item in value.values():
                cls.validate(item, prior, loop=loop)
        elif isinstance(value, list):
            for item in value:
                cls.validate(item, prior, loop=loop)
        elif isinstance(value, str) and value.startswith("$") and not value.startswith("$$"):
            parts = value[1:].split(".")
            if (
                parts[0] == "plan"
                and len(parts) == 2
                and parts[1] in {"name", "targets", "sites", "entities"}
            ):
                return
            if (
                parts[0] == "loop"
                and loop
                and len(parts) >= 2
                and parts[1] in {"iteration", "previous"}
            ):
                return
            if parts[0] != "steps" or len(parts) < 2 or parts[1] not in prior:
                raise ConfigurationError("Step input contains an undefined or forward reference")
            cls.validate_field(prior[parts[1]], parts[2:])

    @classmethod
    def validate_field(cls, schema: type[BaseModel], path: list[str]) -> None:
        """Check known fields while leaving arbitrary JSON objects to runtime validation."""
        cls.field_schema(schema, path)

    @staticmethod
    def field_schema(schema: type[BaseModel], path: list[str]) -> JsonObject:
        """Follow local schema references and reject known missing or scalar child fields."""
        document = schema.model_json_schema()
        current = document
        for component in [*path, None]:
            visited: set[str] = set()
            while isinstance(reference := current.get("$ref"), str):
                if not reference.startswith("#/$defs/") or reference in visited:
                    return {}
                visited.add(reference)
                current = document.get("$defs", {}).get(reference.removeprefix("#/$defs/"), {})
            if component is None:
                return current
            if "anyOf" in current or "oneOf" in current:
                return {}
            properties = current.get("properties", {})
            if component in properties:
                current = properties[component]
            elif current.get("additionalProperties") is False or current.get("type") not in (
                None,
                "object",
            ):
                raise ConfigurationError("Step reference points to an undefined output field")
            else:
                additional = current.get("additionalProperties", {})
                current = additional if isinstance(additional, dict) else {}
        return current

    @classmethod
    def runtime_dependent(cls, value: JsonValue) -> bool:
        """Identify actual runtime substitutions, excluding escaped or embedded dollar text."""
        if isinstance(value, dict):
            return any(cls.runtime_dependent(item) for item in value.values())
        if isinstance(value, list):
            return any(cls.runtime_dependent(item) for item in value)
        return isinstance(value, str) and value.startswith(("$steps.", "$loop."))
