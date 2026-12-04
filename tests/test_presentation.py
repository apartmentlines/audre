"""Verify explicit source composition and pure structured presentation."""

from __future__ import annotations

from typing import override

import subprocess
import sys
from datetime import UTC, datetime
from importlib.resources import files
import tomllib
from uuid import UUID

import pytest

from audre.config.entities import PayloadValidator
from audre.domain.contracts import (
    AttemptId,
    Entity,
    JsonObject,
    PresentationBinding,
    RunId,
    StoredRecord,
)
from audre.domain.errors import ConfigurationError
from audre.presentation.contracts import PresentedContent, SchemaContext
from audre.presentation.registry import PresentationRegistry
from audre.presentation.generic import ContentPreview, GenericAdapter
from audre.presentation.service import PresentationService
from audre.presentation.links import PublicLink
from audre.presentation.contracts import RecordKind
from audre.analytics.classification import ClassificationService


@pytest.fixture
def record() -> StoredRecord:
    """Build a detached published record without a database or collection services."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return StoredRecord(
        id=1,
        entity="example",
        target="one",
        source_identity="one",
        retrieved_at=now,
        first_published_at=now,
        content_changed_at=now,
        run_id=RunId(value=UUID(int=1)),
        attempt_id=AttemptId(value=UUID(int=2)),
        profile="profile",
        plan="plan",
        payload={},
    )


@pytest.fixture
def schema() -> SchemaContext:
    """Retain an immutable historical description separately from live configuration."""
    return SchemaContext(
        entity="example",
        schema_version="1",
        payload_schema={"type": "object"},
        field_descriptions={"reading": "Measured temperature"},
    )


class SampleAdapter:
    """Represent a differently shaped extension without any framework dependency."""

    name: str = "sample"

    def supports(self, schema: SchemaContext) -> bool:
        """Require an explicitly declared extension field."""
        properties = schema.payload_schema.get("properties")
        return isinstance(properties, dict) and "message" in properties

    def present(self, record: StoredRecord, schema: SchemaContext) -> PresentedContent:
        """Expose a differently named text field through the common contract."""
        del schema
        value = record.payload.get("message")
        return PresentedContent(body=value if isinstance(value, str) else None)


def test_registry_rejects_ambiguity_and_unregistered_defaults() -> None:
    """Composition fails before serving when dependencies are not registered."""
    registry = PresentationRegistry()
    adapter = SampleAdapter()
    registry.adapters.register(adapter.name, adapter)
    registry.register_site("example", "sample")
    assert registry.adapters.resolve(registry.sites.resolve("example").adapter) is adapter
    with pytest.raises(ConfigurationError, match="Duplicate"):
        registry.adapters.register("sample", adapter)
    with pytest.raises(ConfigurationError, match="Unknown presentation adapter"):
        registry.register_site("other", "missing")
    with pytest.raises(ConfigurationError, match="Unknown analytics provider"):
        registry.register_site("other", "sample", "missing")
    with pytest.raises(ConfigurationError, match="Duplicate"):
        registry.register_site("example", "sample")


def test_contract_imports_do_not_load_web_or_collectors() -> None:
    """A clean interpreter can use contracts without loading application services."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import audre.presentation.registry; "
            + "assert not any(n == 'flask' or n.startswith('audre.sites') "
            + "for n in sys.modules)",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_generic_preserves_types_and_missing_fields(
    record: StoredRecord, schema: SchemaContext
) -> None:
    """Unknown data stays inspectable with labels from the schema snapshot."""
    record.payload = {"reading": 0, "null": None, "empty": "", "array": [1, {"a": False}]}
    before = record.model_dump()
    result = GenericAdapter().present(record, schema)
    assert result.kind == "record" and result.body is None
    assert {field.name: field.value for field in result.extra_fields} == record.payload
    assert result.extra_fields[0].label == "Measured temperature"
    assert "missing" not in {field.name for field in result.extra_fields}
    assert record.model_dump() == before


@pytest.mark.parametrize("value", [None, 0, "", False, [1, {"nested": None}]])
def test_scalar_and_array_json_preview(
    value: object, record: StoredRecord, schema: SchemaContext
) -> None:
    """Generic inspection handles JSON beyond social objects without flattening values."""
    import json
    from pydantic import JsonValue, TypeAdapter

    parsed = TypeAdapter(JsonValue).validate_python(value)
    preview = ContentPreview.json(parsed)
    assert not preview.truncated and json.loads(preview.text) == value
    fields = ContentPreview.fields(parsed, {})
    assert fields[0].value == value
    presented = GenericAdapter().present(record.model_copy(update={"payload": parsed}), schema)
    assert presented.extra_fields[0].value == value and presented.notices == []


def test_large_generic_values_are_explicitly_bounded(
    record: StoredRecord, schema: SchemaContext
) -> None:
    """A huge field or wide object produces an honest preview and complete-record notice."""
    record.payload = {str(index): "x" * 10000 for index in range(100)}
    result = GenericAdapter().present(record, schema)
    assert len(result.extra_fields) == 1
    assert all(field.truncated and len(str(field.value)) == 4000 for field in result.extra_fields)
    assert result.notices == ["Preview only; read the full record for complete data."]
    preview = ContentPreview.json(record.payload, 17)
    assert preview.truncated and len(preview.text) == 17


def test_schema_context_is_detached_from_snapshot() -> None:
    """Adapters cannot change the stored definition through their context object."""
    snapshot: JsonObject = {
        "entity": "example",
        "schema_version": "1",
        "payload_schema": {"type": "object"},
        "field_descriptions": {"reading": "Historical label"},
    }
    context = SchemaContext.from_snapshot(snapshot)
    context.payload_schema["type"] = "array"
    context.field_descriptions["reading"] = "Changed"
    assert snapshot["payload_schema"] == {"type": "object"}
    assert snapshot["field_descriptions"] == {"reading": "Historical label"}


@pytest.mark.parametrize(
    ("site", "entity_name"), [("facebook", "facebook_groups"), ("reddit", "reddit_subreddits")]
)
def test_starter_formatting_and_independent_classification(
    site: str, entity_name: str, record: StoredRecord
) -> None:
    """Built-ins retain observed text and kinds without inventing titles, media or metrics."""
    entity = Entity.model_validate(
        tomllib.loads(
            files("audre.config").joinpath(f"templates/entities/{entity_name}.toml").read_text()
        )
    )
    schema = SchemaContext.from_snapshot(PayloadValidator(entity).metadata())
    record.entity, record.schema_version = entity.name, entity.schema_version
    record.payload = {
        "id": "one",
        "node_type": "comment",
        "kind": "reply",
        "content": "First line\nObserved body [AUDRE: photograph]",
        "author": {"name": "Alice", "url": "https://example.test/alice"},
    }
    registry = PresentationRegistry.builtins()
    presentation = PresentationService(registry)
    classifier = ClassificationService(registry)
    before = record.model_dump()
    result = presentation.present(record, schema, entity.presentation)
    assert result.kind == "reply" and result.body == record.payload["content"]
    assert result.author and result.author.name == "Alice"
    assert result.title is None and not result.metrics and not result.attachments
    assert classifier.classify(record, schema, entity.presentation).kind == "reply"
    assert record.model_dump() == before
    entity.presentation = PresentationBinding(site=site, adapter="generic")
    assert presentation.present(record, schema, entity.presentation).kind == "record"
    assert classifier.classify(record, schema, entity.presentation).kind == "reply"
    schema.payload_schema = {"type": "object"}
    fallback = presentation.present(record, schema, PresentationBinding(site=site))
    assert fallback.kind == "record" and "Generic display for this schema." in fallback.notices
    assert classifier.classify(record, schema, entity.presentation).kind == "record"


def test_overrides_and_unknown_names(record: StoredRecord, schema: SchemaContext) -> None:
    """A differently shaped source integrates by registration and configuration alone."""
    registry = PresentationRegistry.builtins()
    registry.adapters.register("sample", SampleAdapter())
    registry.register_site("linkedin", "sample")
    record.payload = {"message": "A professional update"}
    schema.payload_schema = {"properties": {"message": {"type": "string"}}}
    service = PresentationService(registry)
    assert (
        service.present(record, schema, PresentationBinding(site="linkedin")).body
        == "A professional update"
    )
    assert (
        service.present(record, schema, PresentationBinding(site="facebook", adapter="sample")).body
        == "A professional update"
    )
    assert service.present(record, schema, PresentationBinding()).kind == "record"
    for binding in (
        PresentationBinding(adapter="unknown"),
        PresentationBinding(site="unknown"),
        PresentationBinding(analytics="unknown"),
        PresentationBinding(site="unknown", adapter="sample"),
    ):
        with pytest.raises(ConfigurationError, match="Unknown"):
            service.present(record, schema, binding)


class BrokenAdapter(SampleAdapter):
    """Simulate an extension that mutates its detached input then fails."""

    name: str = "broken"

    @override
    def present(self, record: StoredRecord, schema: SchemaContext) -> PresentedContent:
        """Deliberately fail without exposing the exception message to readers or logs."""
        record.payload["message"] = "mutated"
        schema.field_descriptions["message"] = "mutated"
        raise RuntimeError("secret payload content")


def test_failure_is_detached_and_sanitized(
    record: StoredRecord, schema: SchemaContext, caplog: pytest.LogCaptureFixture
) -> None:
    """Extension errors do not damage the original values used by generic fallback."""
    registry = PresentationRegistry.builtins()
    registry.adapters.register("broken", BrokenAdapter())
    record.payload = {"message": "original"}
    schema.payload_schema = {"properties": {"message": {"type": "string"}}}
    result = PresentationService(registry).present(
        record, schema, PresentationBinding(adapter="broken")
    )
    assert result.extra_fields[0].value == "original"
    assert record.payload == {"message": "original"}
    assert "message" not in schema.field_descriptions
    assert "source formatter unavailable" in result.notices[0]
    assert "secret payload content" not in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "//example.test",
        "https://u:p@example.test",
        "https://[",
        "http://example.test:99999",
        "https://example.test/\nx",
        "https://example.test\\@other.test",
        "https://",
    ],
)
def test_unsafe_links_are_omitted(url: str) -> None:
    """Body links are not fetched; executable or malformed destinations are omitted."""
    assert PublicLink.validate(url) is None


@pytest.mark.parametrize(
    "url", ["https://example.test/a?q=one#two", "http://[::1]:8001/", "https://example.test/"]
)
def test_public_links_are_retained(url: str) -> None:
    """Absolute HTTP links with no embedded credentials remain inspectable."""
    assert PublicLink.validate(url) == url


class SampleProvider:
    """A provider can exist independently of a source-specific formatter."""

    name: str = "sample_metrics"

    def supports(self, schema: SchemaContext) -> bool:
        """Accept the synthetic example schema."""
        return schema.schema_version == "1"

    def classify(self, record: StoredRecord, schema: SchemaContext) -> RecordKind:
        """Recognize a different source field without invoking any display code."""
        del schema
        if record.payload.get("fail"):
            raise RuntimeError("secret analytics payload")
        return "post" if record.payload.get("category") == "article" else "record"


def test_independent_provider_and_failure(
    record: StoredRecord, schema: SchemaContext, caplog: pytest.LogCaptureFixture
) -> None:
    """Explicit source classification survives display overrides and signals failed totals."""
    registry = PresentationRegistry.builtins()
    registry.analytics.register("sample_metrics", SampleProvider())
    registry.register_site("linkedin", "generic", "sample_metrics")
    service = ClassificationService(registry)
    binding = PresentationBinding(site="linkedin")
    record.payload = {"category": "article"}
    assert service.classify(record, schema, binding).kind == "post"
    assert PresentationService(registry).present(record, schema, binding).kind == "record"
    record.payload = {"fail": True}
    failed = service.classify(record, schema, binding)
    assert failed.unavailable and failed.kind == "record" and failed.notice
    assert "secret analytics payload" not in caplog.text
    schema.schema_version = "2"
    unsupported = service.classify(record, schema, binding)
    assert not unsupported.unavailable and unsupported.kind == "record"


@pytest.mark.parametrize("content", [None, "", "plain text"])
def test_source_values_use_snapshot_and_no_network(
    content: str | None, record: StoredRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Current configuration cannot reinterpret historical fields or trigger source access."""

    def forbidden(*args: object, **kwargs: object) -> None:
        """Fail any attempted network connection from a pure formatter."""
        del args, kwargs
        raise AssertionError("network access from presentation")

    monkeypatch.setattr("socket.socket.connect", forbidden)
    entity = Entity.model_validate(
        tomllib.loads(
            files("audre.config").joinpath("templates/entities/facebook_groups.toml").read_text()
        )
    )
    snapshot = PayloadValidator(entity).metadata()
    entity.payload_schema = {"type": "object"}
    entity.schema_version = "99"
    schema = SchemaContext.from_snapshot(snapshot, entity)
    record.payload = {"id": "one", "node_type": "post", "kind": "post", "content": content}
    record.schema_version = "3"
    service = PresentationService(PresentationRegistry.builtins())
    result = service.present(record, schema, entity.presentation)
    assert result.body == content and result.kind == "post"
    assert not result.metrics and not result.attachments
    assert bool(result.notices) == (content is None)


@pytest.mark.parametrize("site,version", [("facebook", "2"), ("facebook", "3"), ("reddit", "2")])
def test_builtin_defaults_without_presentation_config(
    site: str, version: str, record: StoredRecord
) -> None:
    """Recognize stored built-in namespaces and their published schemas without config edits."""
    entity_name = "facebook_groups" if site == "facebook" else "reddit_subreddits"
    entity = Entity.model_validate(
        tomllib.loads(
            files("audre.config").joinpath(f"templates/entities/{entity_name}.toml").read_text()
        )
    )
    entity.schema_version = version
    entity.presentation = None
    schema = SchemaContext.from_snapshot(PayloadValidator(entity).metadata())
    if site == "facebook" and version == "2":
        properties = schema.payload_schema["properties"]
        assert isinstance(properties, dict)
        schema.payload_schema["node_type"] = properties.pop("node_type")
    record.entity = entity_name
    record.schema_version = version
    record.payload = {
        "id": "one",
        "node_type": "post",
        "kind": "post",
        "content": "First paragraph\n\nSecond paragraph",
    }
    registry = PresentationRegistry.builtins()
    assert (
        PresentationService(registry).present(record, schema, None).body
        == record.payload["content"]
    )
    assert ClassificationService(registry).classify(record, schema, None).kind == "post"
    assert (
        PresentationService(registry)
        .present(record, schema, PresentationBinding(adapter="generic"))
        .kind
        == "record"
    )
    schema.schema_version = "unknown"
    assert ClassificationService(registry).classify(record, schema, None).kind == "record"
    assert PresentationService(registry).present(record, schema, None).kind == "record"
