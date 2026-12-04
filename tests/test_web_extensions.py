"""Execute the packaged extension reference through real configuration and common web routes."""

from __future__ import annotations

from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from audre.config.entities import EntityLoader, IdentityResolver
from audre.domain.contracts import (
    AttemptId,
    CollectedRecord,
    Entity,
    IdentityDefinition,
    JsonObject,
    RunId,
)
from audre.examples.web_extensions import ExampleWebExtensions
from audre.storage.database import Database
from audre.storage.publication import PublicationContext, Publisher
from audre.web.app import create_app
from .test_web import Links


class ExtensionFixture:
    """Publish synthetic data without adding a collector, storage adapter or route."""

    def __init__(self, database: Database, directory: Path) -> None:
        self.database: Database = database
        folder = directory / "entities"
        folder.mkdir()
        folder.joinpath("linkedin_updates.toml").write_text(
            files("audre.examples").joinpath("linkedin.toml").read_text()
        )
        children = {
            "inherited": "",
            "compact": '[presentation]\nadapter = "linkedin_compact"\nanalytics = "linkedin_metrics"\n',
            "generic_metrics": '[presentation]\nadapter = "generic"\nanalytics = "linkedin_metrics"\n',
            "cleared": 'clear = ["presentation"]\n',
            "unsupported": 'schema_version = "2"\n',
        }
        for name, extra in children.items():
            folder.joinpath(f"{name}.toml").write_text(
                f'name = "{name}"\nparent = "linkedin_updates"\n{extra}'
            )
        loader = EntityLoader(directory)
        self.entities: dict[str, Entity] = {
            name: loader.load(name) for name in ["linkedin_updates", *children]
        }
        self.now: datetime = datetime(2026, 1, 10, tzinfo=UTC)

    def record(
        self, entity: Entity, identity: str, payload: JsonObject, parent: str | None = None
    ) -> CollectedRecord:
        """Keep shared identities and dates separate from the extension's source JSON."""
        values = {"id": identity, **payload}
        return CollectedRecord(
            entity=entity.name,
            source_identity=IdentityResolver().resolve(entity, values, "one"),
            source_parent_identity=parent,
            target="one",
            retrieved_at=self.now,
            source_posted_at=self.now,
            schema_version=entity.schema_version,
            payload=values,
        )

    def publish(self, records: list[CollectedRecord]) -> None:
        """Use ordinary permanent schema/publication handling, including recollection."""
        Publisher(self.database).publish(
            records,
            self.entities,
            PublicationContext(
                run_id=RunId(value=uuid4()),
                attempt_id=AttemptId(value=uuid4()),
                profile="example",
                plan="example",
            ),
            self.now,
        )


def test_packaged_example_inheritance_overrides_fallback_and_metrics(
    database: Database, tmp_path: Path
) -> None:
    """One registration composes formatting, generic fallback and metrics across existing routes."""
    fixture = ExtensionFixture(database, tmp_path)
    records: list[CollectedRecord] = []
    for entity in fixture.entities.values():
        root = fixture.record(
            entity,
            "post",
            {
                "category": "update",
                "message": "Starting a project",
                "creator": "Taylor Example",
                "impressions": 0,
                "unmapped": {"keep": [1, None]},
            },
        )
        child = fixture.record(
            entity,
            "comment",
            {"category": "comment", "message": "A useful reply", "impressions": 3},
            root.source_identity,
        )
        reply = fixture.record(
            entity,
            "reply",
            {"category": "reply", "message": "", "impressions": None},
            child.source_identity,
        )
        records.extend([root, child, reply])
    measurements = Entity(
        name="measurements",
        display_name="Measurements",
        identity=IdentityDefinition(fields=["id"]),
        payload_schema={"type": "object"},
    )
    fixture.entities["measurements"] = measurements
    records.append(
        fixture.record(
            measurements, "reading", {"reading": 0, "optional": None, "nested": {"samples": [1, 2]}}
        )
    )
    fixture.publish(records)
    fixture.publish([records[0]])
    fixture.entities["unsupported"].schema_version = "1"
    registry = ExampleWebExtensions.registry()
    client = create_app(database, fixture.entities, registry=registry).test_client()
    origin = "http://127.0.0.1:8001"
    for name in (
        "linkedin_updates",
        "inherited",
        "compact",
        "generic_metrics",
        "cleared",
        "unsupported",
    ):
        response = client.get(f"/entities/{name}?view=chronological", base_url=origin)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "Starting a project" in html and "unmapped" in html
        if name == "compact":
            assert "Compact example formatter." in html
        if name in {"generic_metrics", "cleared", "unsupported"}:
            assert "Collected fields" in html
        if name == "unsupported":
            assert "Generic display for this schema" in html
        links = Links(html).links
        thread = next(value for value in links if "/threads/" in value and "focus=" in value)
        thread_response = client.get(thread, base_url=origin)
        assert thread_response.status_code == 200 and b"Focused record" in thread_response.data
        analytics = client.get(f"/analytics?entity={name}", base_url=origin)
        assert analytics.status_code == 200
        if name in {"linkedin_updates", "inherited", "compact", "generic_metrics"}:
            assert (
                b"Latest observed impressions" in analytics.data
                and b"3.0 impressions" in analytics.data
            )
            assert b"Eligible records: 2" in analytics.data
        elif name == "unsupported":
            assert b"Unclassified records retain generic counts" in analytics.data
        else:
            assert b"No source analytics provider selected" in analytics.data
    assert (
        fixture.entities["inherited"].presentation
        == fixture.entities["linkedin_updates"].presentation
    )
    assert fixture.entities["cleared"].presentation is None
    assert fixture.entities["compact"].presentation is not None
    assert fixture.entities["compact"].presentation.site is None
    generic = client.get("/entities/measurements", base_url=origin)
    assert (
        generic.status_code == 200
        and b"Collected fields" in generic.data
        and b"samples" in generic.data
    )
    metrics = client.get("/analytics?entity=measurements", base_url=origin)
    assert metrics.status_code == 200 and b"No source analytics provider selected" in metrics.data
