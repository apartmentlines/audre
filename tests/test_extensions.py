"""Exercise an independent site/entity through the shared runner and storage boundary."""

from __future__ import annotations

from pydantic import BaseModel

from typing import override

from datetime import UTC, datetime, timedelta
import json
import zipfile

import pytest
from playwright.sync_api import Route

from audre.browser.session import BrowserSession
from audre.config.credentials import Credentials
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.diagnostics.events import EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.service import DiagnosticService
from audre.domain.contracts import CollectedRecord, Entity, JsonObject, Outcome
from audre.domain.errors import ConfigurationError
from audre.domain.interfaces import IdentityResolution, StepContext
from audre.domain.queries import RecordQuery
from audre.domain.targets import TargetMetadata
from audre.domain.retrieval import (
    CollectionCompletion,
    CollectionScope,
    FeedCompletion,
    FeedObservation,
    RetrievalSettings,
    TargetCollection,
)
from audre.plans.runner import RunService
from audre.sites.login import FormLoginSite
from audre.sites.registry import Sites
from audre.storage.database import Database
from audre.storage.queries import RecordQueries
from audre.storage.tracking import CollectionTracking


class CatalogSite(FormLoginSite):
    """Read a small complete catalog using an unrelated schema and a single source feed."""

    name: str = "catalog"
    home_url: str = "https://catalog.example/"
    login_url: str = "https://catalog.example/login/"
    authenticated_selector: str = "#account"
    username_selector: str = "#username"
    password_selector: str = "#password"
    submit_selector: str = "#submit"
    collection_settings: type[BaseModel] = RetrievalSettings
    target: str = "https://catalog.example/products/"

    @override
    def canonical_target(self, target: str) -> str:
        """Reject other locations before browser access."""
        if target != self.target:
            raise ConfigurationError("Catalog target must be the products page")
        return target

    @override
    def validate_entity(self, entity: Entity, identities: IdentityResolution) -> None:
        """Require identities resolvable from the catalog's product key."""
        identities.resolve(entity, {"sku": "example"}, self.target)

    @override
    def collect(
        self, target: str, entity: Entity, settings: JsonObject, context: StepContext
    ) -> TargetCollection:
        """Observe rendered values and an explicit feed end through the owned browser."""
        context.check()
        browser = context.browsers[self.name]
        browser.navigate(self.canonical_target(target))
        self.require_authenticated(browser, timeout_ms=5_000)
        browser.wait_visible("#complete")
        payload: JsonObject = {
            "sku": browser.text("#sku"),
            "price_cents": int(browser.text("#price")),
        }
        posted = datetime.fromisoformat(browser.text("#posted"))
        identity = context.identities.resolve(entity, payload, target)
        scope = CollectionScope(entity=entity.name, site=self.name, target=target)
        options = RetrievalSettings.model_validate(settings)
        return TargetCollection(
            records=[
                CollectedRecord(
                    entity=entity.name,
                    target=target,
                    source_identity=identity,
                    source_posted_at=posted,
                    retrieved_at=datetime.now(UTC),
                    payload=payload,
                )
            ],
            completion=CollectionCompletion(
                scope=scope,
                requested_target=target,
                source_target_id="catalog-42",
                run_start=context.collection_attempt.run_start,
                metadata=TargetMetadata(
                    target=target,
                    observed_at=context.collection_attempt.run_start,
                    name="Fixture",
                    description="",
                    source_created_at=None,
                    member_count=10,
                ),
                passes=[
                    FeedCompletion(
                        pass_name="inventory",
                        cutoff=context.collection_attempt.run_start
                        - timedelta(days=options.historical_backstop_days),
                        reason="feed_exhausted",
                        observations=[FeedObservation(source_identity=identity, created_at=posted)],
                    )
                ],
            ),
        )


@pytest.mark.browser
def test_registered_site_and_entity_publish_query_and_recollect_without_adapter_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A third site uses real browser ownership, receipts, tracking, deduplication and queries."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.execution.max_attempts = 1
    setup.settings.diagnostics.snapshots = True
    setup.settings.diagnostics.screenshots = True
    setup.settings.diagnostics.traces = True
    (setup.paths.config_dir / "entities" / "products.toml").write_text("""name = "products"
display_name = "Products"
[identity]
fields = ["sku"]
include_target = true
[payload_schema]
type = "object"
required = ["sku", "price_cents"]
additionalProperties = false
[payload_schema.properties.sku]
type = "string"
[payload_schema.properties.price_cents]
type = "integer"
""")
    (setup.paths.config_dir / "plans" / "catalog.toml").write_text("""name = "catalog"
sites = ["catalog"]
entities = ["products"]
targets = ["https://catalog.example/products/"]
requires_targets = true
[[steps]]
id = "read"
kind = "python"
implementation = "catalog_collect"
input_schema = "collection_request"
output_schema = "collected_records"
[steps.inputs]
entity = "products"
targets = "$plan.targets"
""")
    for profile in ("catalog_one", "catalog_two"):
        (setup.paths.config_dir / "profiles" / f"{profile}.toml").write_text(
            f'name = "{profile}"\nplans = ["catalog"]\npacing = "fast"\n'
        )
    posted = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    paths = []
    price = 1250

    def respond(route: Route) -> None:
        if route.request.url != CatalogSite.target:
            route.abort()
            return
        route.fulfill(
            content_type="text/html",
            body='<div id="account">Signed in</div><p id="sku">item-1</p>'
            + f'<p id="price">{price}</p><time id="posted">{posted.isoformat()}</time>'
            + '<p id="complete">End of catalog</p>',
        )

    launch = BrowserSession.launch

    def routed_launch(browser: BrowserSession) -> None:
        launch(browser)
        paths.append(browser.directory)
        browser.owned_page().context.route("**/*", respond)

    monkeypatch.setattr(BrowserSession, "launch", routed_launch)
    sites = Sites.builtins()
    originals = {name: sites.resolve(name) for name in sites.names()}
    sites.register("catalog", CatalogSite())
    database = Database(setup.paths.database_url(setup.settings))
    try:
        service = RunService(setup, Credentials({}), EventWriter(database, SecretRedactor()), sites)
        for profile, counts in (
            ("catalog_one", (1, 0, 0)),
            ("catalog_two", (0, 0, 1)),
            ("catalog_one", (0, 1, 0)),
        ):
            if counts[1]:
                price = 1500
            result = service.run(profile)
            assert result.run.outcome == Outcome.SUCCEEDED, result
            publication = result.attempts[0].targets[0].publication
            assert publication is not None
            assert (publication.inserted, publication.updated, publication.unchanged) == counts
        page = RecordQueries(database).query(RecordQuery(entities=["products"]))
        assert page.total_matches == 1
        assert page.records[0].record.payload == {"sku": "item-1", "price_cents": 1500}
        snapshot = CollectionTracking(database).snapshot(["products"], ["catalog"])
        assert (
            snapshot[("products", "catalog", CatalogSite.target)]["inventory"].newest_timestamp
            == posted
        )
        assert len(set(paths)) == 2
        assert all(sites.resolve(name) is module for name, module in originals.items())
        bundle_path = DiagnosticService(setup, service.writer).export(result.run.id.value)
        with zipfile.ZipFile(bundle_path) as bundle:
            artifacts = json.loads(bundle.read("evidence.json"))["artifacts"]
            assert {item["kind"] for item in artifacts} == {"snapshot", "screenshot", "trace"}
            assert all(item["included"] for item in artifacts)
            snapshot = next(item for item in artifacts if item["kind"] == "snapshot")
            assert "item-1" in bundle.read(snapshot["path"]).decode()
    finally:
        database.close()
