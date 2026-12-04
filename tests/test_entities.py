"""Verify metadata inheritance, identities and omission-preserving validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from audre.config.entities import EntityLoader, IdentityResolver, PayloadValidator
from audre.domain.contracts import Entity, IdentityDefinition, JsonObject, PresentationBinding
from audre.domain.errors import ConfigurationError
from audre.domain.registry import Registry
from audre.storage.catalog import EntityCatalog
from audre.storage.database import Database


@pytest.fixture
def content_entity() -> Entity:
    """A discussion schema with nested, nullable and optional fields."""
    return Entity(
        name="content",
        display_name="Content",
        payload_schema={
            "type": "object",
            "required": ["id", "content"],
            "properties": {
                "id": {"type": "string"},
                "kind": {"enum": ["post", "reply"]},
                "content": {"type": ["string", "null"]},
                "author": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "url": {"type": "string"}},
                    "additionalProperties": False,
                },
                "labels": {"type": "array", "items": {"type": "string"}, "default": []},
            },
            "additionalProperties": False,
        },
        identity=IdentityDefinition(fields=["kind", "id"], include_target=True),
        field_descriptions={"content": "The observed content"},
    )


def test_creation_and_partial_update_preserve_meaning(content_entity: Entity) -> None:
    """New records require content; partial recollection preserves unseen values."""
    validator = PayloadValidator(content_entity)
    original: JsonObject = {
        "id": "1",
        "content": "hello",
        "author": {"name": "Alice", "url": "https://example.test/alice"},
        "labels": ["one"],
    }
    with pytest.raises(ConfigurationError):
        validator.create({"id": "1"})
    merged = validator.update(original, {"author": {"name": "Renamed"}})
    assert merged["content"] == "hello"
    assert merged["author"] == {"name": "Renamed", "url": "https://example.test/alice"}
    assert original["author"] == {"name": "Alice", "url": "https://example.test/alice"}
    assert validator.update(original, {}) == original
    cleared = validator.update(original, {"content": None, "labels": [], "author": {}})
    assert cleared == {"id": "1", "content": None, "labels": [], "author": {}}
    assert validator.create({"id": "1", "content": ""}) == {"id": "1", "content": ""}
    with pytest.raises(ConfigurationError):
        validator.update(original, {"labels": None})


def test_differently_shaped_entity_has_its_own_schema() -> None:
    """Schema validation is generic instead of assuming social-content fields."""
    entity = Entity(
        name="measurements",
        display_name="Measurements",
        identity=IdentityDefinition(fields=["sensor"]),
        schema_version="2",
        payload_schema={
            "type": "object",
            "required": ["sensor", "reading"],
            "properties": {
                "sensor": {"type": "integer"},
                "reading": {"type": "number", "minimum": 0},
            },
            "additionalProperties": False,
        },
    )
    validator = PayloadValidator(entity)
    assert validator.create({"sensor": 7, "reading": 3.5})["reading"] == 3.5
    assert validator.update({"sensor": 7, "reading": 3.5}, {"reading": 4})["sensor"] == 7
    with pytest.raises(ConfigurationError):
        validator.create({"sensor": 7, "reading": -1})
    assert validator.metadata()["schema_version"] == "2"


def test_inheritance_merges_fields_replaces_rules_and_clears(tmp_path: Path) -> None:
    """A child shares metadata but retains its own namespace and complete rules."""
    directory = tmp_path / "entities"
    directory.mkdir()
    (directory / "base.toml").write_text(
        'name = "base"\ndisplay_name = "Base"\nbase_url = "https://example.test"\n'
        + 'tracking_policy = "version"\n'
        + '[payload_schema]\ntype = "object"\n'
        + '[identity]\nfields = ["id"]\ninclude_target = true\n'
        + '[field_descriptions]\ncontent = "Text"\nauthor = "Name"\n'
        + '[mappings]\ntext = "content"\n'
    )
    (directory / "child.toml").write_text(
        'name = "child"\nparent = "base"\ndisplay_name = "Child"\n'
        + 'clear = ["base_url", "mappings"]\n'
        + '[identity]\nfields = ["kind", "id"]\n'
        + '[field_descriptions]\ncontent = "Child text"\n'
    )
    loader = EntityLoader(tmp_path)
    parent = loader.load("base")
    child = loader.load("child")
    assert parent.name == "base" and child.name == "child"
    assert child.parent == "base"
    assert child.field_descriptions == {"content": "Child text", "author": "Name"}
    assert child.base_url is None and not child.mappings
    assert child.tracking_policy == "version"
    assert child.identity.fields == ["kind", "id"]
    assert not child.identity.include_target
    assert parent.base_url == "https://example.test" and parent.identity.include_target
    (directory / "child.toml").write_text('name = "child"\nparent = "base"\nclear = ["identity"]\n')
    with pytest.raises(ConfigurationError, match="clear permits"):
        loader.load("child")


def test_missing_parents_and_cycles_rejected(tmp_path: Path) -> None:
    """Unresolvable inheritance cannot reach storage or execution."""
    directory = tmp_path / "entities"
    directory.mkdir()
    (directory / "a.toml").write_text('name = "a"\nparent = "b"\n')
    loader = EntityLoader(tmp_path)
    with pytest.raises(ConfigurationError, match="file not found"):
        loader.load("a")
    (directory / "b.toml").write_text('name = "b"\nparent = "a"\n')
    with pytest.raises(ConfigurationError, match="a -> b -> a"):
        loader.load("a")


def test_schema_registry_and_local_references(tmp_path: Path) -> None:
    """Schema references use explicit registration; validation never fetches URLs."""
    directory = tmp_path / "entities"
    directory.mkdir()
    (directory / "sample.toml").write_text(
        'name = "sample"\ndisplay_name = "Sample"\nschema_ref = "sample"\n'
        + '[identity]\nfields = ["id"]\n'
    )
    schemas = Registry[JsonObject]("payload schema")
    schemas.register(
        "sample",
        {
            "$defs": {"identifier": {"type": "integer"}},
            "type": "object",
            "properties": {"id": {"$ref": "#/$defs/identifier"}},
        },
    )
    entity = EntityLoader(tmp_path, schemas).load("sample")
    assert PayloadValidator(entity).create({"id": 1}) == {"id": 1}
    with pytest.raises(ConfigurationError):
        PayloadValidator(entity).create({"id": "wrong type"})
    entity.payload_schema = {"$ref": "https://example.test/schema"}
    with pytest.raises(ConfigurationError, match="document-local"):
        PayloadValidator(entity)
    entity.payload_schema = {"type": "not-a-json-type"}
    with pytest.raises(ConfigurationError, match="invalid payload_schema"):
        PayloadValidator(entity)


def test_identity_scopes_types_and_composite_boundaries(content_entity: Entity) -> None:
    """Source IDs reused across targets/types cannot collide within an entity."""
    resolver = IdentityResolver()
    payload: JsonObject = {"kind": "post", "id": "1"}
    original = resolver.resolve(content_entity, payload, "one")
    assert original != resolver.resolve(content_entity, payload, "two")
    assert original != resolver.resolve(content_entity, {"kind": "reply", "id": "1"}, "one")
    assert original != resolver.resolve(content_entity, {"kind": "post", "id": 1}, "one")
    with pytest.raises(ConfigurationError, match="missing identity field"):
        resolver.resolve(content_entity, {"id": "1"}, "one")


def test_registered_identity_rule(content_entity: Entity) -> None:
    """Custom identity behavior needs registration, not changes to storage."""
    resolver = IdentityResolver()
    resolver.rules.register("source", lambda values, target: str(values["id"]))
    content_entity.identity = IdentityDefinition(rule="source")
    assert resolver.resolve(content_entity, {"id": "42"}, "one") == '["42"]'
    content_entity.identity = IdentityDefinition(rule="unknown")
    with pytest.raises(ConfigurationError, match="Unknown identity rule"):
        resolver.resolve(content_entity, {"id": "42"}, "one")


def test_presentation_inherits_replaces_and_clears(tmp_path: Path) -> None:
    """Display bindings replace as a whole and never merge record namespaces."""
    directory = tmp_path / "entities"
    directory.mkdir()
    (directory / "base.toml").write_text(
        'name = "base"\ndisplay_name = "Base"\n'
        + '[payload_schema]\ntype = "object"\n[identity]\nfields = ["id"]\n'
        + '[presentation]\nsite = "facebook"\nadapter = "custom"\nanalytics = "metrics"\n'
    )
    child = directory / "child.toml"
    prefix = 'name = "child"\nparent = "base"\n'
    loader = EntityLoader(tmp_path)
    child.write_text(prefix)
    assert loader.load("child").presentation == loader.load("base").presentation
    child.write_text(prefix + '[presentation]\nsite = "reddit"\n')
    assert loader.load("child").presentation == PresentationBinding(site="reddit")
    child.write_text(prefix + "[presentation]\n")
    assert loader.load("child").presentation == PresentationBinding()
    child.write_text(prefix + 'clear = ["presentation"]\n')
    assert loader.load("child").presentation is None
    child.write_text(prefix + 'clear = ["presentation"]\n[presentation]\n')
    with pytest.raises(ConfigurationError, match="cannot both clear and set"):
        loader.load("child")
    child.write_text(prefix + '[presentation]\nadapter = "package.module:Class"\n')
    with pytest.raises(ConfigurationError):
        loader.load("child")


def test_presentation_does_not_change_published_schema(
    tmp_path: Path, content_entity: Entity
) -> None:
    """Operational binding edits retain the exact stored definition and digest."""
    database = Database(f"sqlite:///{tmp_path / 'schema.sqlite'}")
    database.upgrade()
    try:
        with database.transaction() as session:
            original = EntityCatalog().ensure_schema(session, content_entity)
            digest = original.definition_digest
            definition = original.definition.copy()
        content_entity.presentation = PresentationBinding(site="facebook", adapter="custom")
        with database.transaction() as session:
            current = EntityCatalog().ensure_schema(session, content_entity)
            assert current.definition_digest == digest
            assert current.definition == definition
            assert "presentation" not in current.definition
    finally:
        database.close()
