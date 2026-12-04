"""Exercise target discovery, record context and historical reads through real MCP."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import delete

from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.errors import AudreError, ConfigurationError
from audre.domain.queries import RecordQuery
from audre.domain.target_queries import TargetHistoryQuery, TargetIdentity, TargetQuery
from audre.mcp.address import ServiceAddress
from audre.mcp.observations import ObservationTools
from audre.mcp.transport import ObservationTransport
from audre.storage.database import Database
from audre.storage.queries import RecordQueries
from audre.storage.tables import FeedTrackingRow, TargetResolutionRow
from audre.storage.target_observations import TargetObservations
from audre.users.observation import AuthorizedObservation
from audre.users.service import AuthorizationDenied, UserService
from .browse_support import BrowseFixture
from .test_mcp_transport import HTTPServer, MCPClient
from .test_retrieval_tracking import NOW, TrackingFixture


def test_mcp_target_discovery_records_and_history(database: Database) -> None:
    """Discover typed tools and follow a name search through records and membership pages."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    fixture = TrackingFixture(database)
    for hours, count in ((0, 0), (2, 10), (1, 10), (3, None)):
        collection = fixture.collection(run_start=NOW + timedelta(hours=hours))
        collection.completion.metadata.name = "Housing community"
        collection.completion.metadata.description = "Local housing discussions"
        collection.completion.metadata.member_count = count
        fixture.publish(collection)
    server = HTTPServer()
    setup.settings.mcp.port = server.port
    address = ServiceAddress.resolve(setup.settings.mcp, no_auth=True)
    server.start(
        ObservationTransport(address, ObservationTools(setup, database, no_auth=True)).application()
    )
    try:
        with httpx.Client(
            base_url=address.origin, headers={"Accept": "application/json, text/event-stream"}
        ) as http:
            client = MCPClient(http)
            client.initialize()
            listing = {
                tool["name"]: tool
                for tool in client.request("tools/list").json()["result"]["tools"]
            }
            assert set(listing) == {
                "records",
                "schemas",
                "events",
                "status",
                "targets",
                "target_history",
                "entities",
                "analytics",
                "evidence",
            }
            assert all(tool["annotations"]["readOnlyHint"] for tool in listing.values())
            assert "TargetIdentity" in str(listing["records"]["inputSchema"])
            assert "target_metadata" in str(listing["records"]["outputSchema"])
            assert "source_created_at" in str(listing["targets"]["outputSchema"])
            assert "since" in str(listing["target_history"]["inputSchema"])
            metadata_fields = listing["targets"]["outputSchema"]["$defs"]["TargetInfo"][
                "properties"
            ]
            for field, meaning in (
                ("target", "canonical"),
                ("source_created_at", "creation"),
                ("first_observed_at", "earliest"),
                ("last_observed_at", "freshness"),
                ("member_count", "subscribers"),
                ("member_count_observed_at", "unavailable"),
            ):
                assert meaning in metadata_fields[field]["description"].lower()
            record_fields = listing["records"]["inputSchema"]["$defs"]["RecordQuery"]["properties"]
            assert "next_after_publication" in record_fields["after_publication"]["description"]
            assert "is_match=false" in record_fields["mode"]["description"]
            assert "unchanged selection" in record_fields["cursor"]["description"]
            history_fields = listing["target_history"]["inputSchema"]["$defs"][
                "TargetHistoryQuery"
            ]["properties"]
            assert "Inclusive" in history_fields["since"]["description"]
            assert "Exclusive" in history_fields["until"]["description"]
            event_fields = listing["events"]["inputSchema"]["$defs"]["EventQuery"]["properties"]
            assert "resume_cursor" in event_fields["resume"]["description"]
            assert "zero" in event_fields["tail"]["description"]
            inventory = client.call("entities", {"query": {}})["structuredContent"]
            assert "discussion" in {item["entity"] for item in inventory["entities"]}
            entity = client.call(
                "entities", {"query": {"entity": "discussion", "include_summary": True}}
            )["structuredContent"]["entities"][0]
            assert entity["collection"]["counts"]["records"] == 2
            target = {"entity": "discussion", "target": fixture.scope.target}
            summary = client.call("targets", {"query": target | {"include_summary": True}})[
                "structuredContent"
            ]
            assert summary["collection_summaries"][0]["counts"]["records"] == 2
            assert summary["collection_summaries"][0]["target"] == target["target"]
            analytics = client.call("analytics", {"query": target})["structuredContent"]
            assert analytics["records"] == 2 and analytics["latest_publication"] is not None
            assert all(feed["target"] == target["target"] for feed in analytics["feeds"])
            found = client.call("targets", {"query": {"entity": "discussion", "search": "HOUSING"}})
            info = found["structuredContent"]["targets"][0]
            assert info["target"] == target["target"] and info["member_count"] is None
            assert info["description"] == "Local housing discussions"
            exact = client.call("targets", {"query": target})["structuredContent"]
            assert exact["targets"] == [info] and exact["next_cursor"] is None
            records = client.call("records", {"query": {"targets": [target]}})["structuredContent"]
            assert records["total_matches"] == 2 and records["target_metadata"] == [info]
            child = records["records"][1]["record"]["id"]
            context = client.call(
                "records", {"query": {"record_ids": [child], "mode": "new_in_context"}}
            )["structuredContent"]
            assert len(context["records"]) == 2 and context["target_metadata"] == [info]
            history = client.call("target_history", {"query": target | {"page_size": 2}})[
                "structuredContent"
            ]
            next_page = client.call(
                "target_history", {"query": target | {"cursor": history["next_cursor"]}}
            )["structuredContent"]
            assert [
                item["member_count"] for item in history["observations"] + next_page["observations"]
            ] == [None, 10, 10, 0]
            assert next_page["next_cursor"] is None and next_page["site"] == "reddit"
            assert client.call("targets", {"query": target | {"search": "housing"}})["isError"]
            assert client.call("target_history", {"query": target | {"page_size": 0}})["isError"]
            missing = client.call("targets", {"query": target | {"target": "missing"}})
            assert missing["isError"] and "Target not found in this entity" in str(missing)
            empty = client.call("targets", {"query": {"entity": "reddit_subreddits"}})[
                "structuredContent"
            ]
            assert empty["targets"] == []
    finally:
        server.close()


def test_target_inventory_missing_metadata_duplicate_names_and_scope(database: Database) -> None:
    """Search before paging, retain empty communities and preserve canonical identities."""
    for community in ("alpha", "beta"):
        fixture = TrackingFixture(database, community=community)
        collection = fixture.collection(empty=True)
        collection.completion.metadata.name = "Same 100% name"
        fixture.publish(collection)
    with database.transaction() as session:
        session.execute(delete(FeedTrackingRow))
        session.execute(delete(TargetResolutionRow))
    raw = BrowseFixture(database)
    raw.publish([raw.record("legacy", target="z-record-only")])
    other = TrackingFixture(database, entity="other", community="hidden")
    other.publish(other.collection(empty=True))
    reader = TargetObservations(database)
    request = TargetQuery(entity="discussion", search="100%", page_size=1)
    first = reader.targets(request)
    second = reader.targets(request.model_copy(update={"cursor": first.next_cursor}))
    assert len(first.targets) == len(second.targets) == 1
    assert first.targets[0].name == second.targets[0].name
    assert first.targets[0].target != second.targets[0].target
    assert second.next_cursor is None
    assert not reader.targets(TargetQuery(entity="discussion", search="100_")).targets
    all_targets = reader.targets(TargetQuery(entity="discussion"))
    assert len(all_targets.targets) == 3
    assert all_targets.targets[-1].target == "z-record-only"
    assert all_targets.targets[-1].last_observed_at is None
    assert (
        reader.history(TargetHistoryQuery(entity="discussion", target="z-record-only")).observations
        == []
    )
    with pytest.raises(ConfigurationError, match="permissions"):
        reader.targets(TargetQuery(entity="discussion", cursor=first.next_cursor))
    with pytest.raises(ConfigurationError, match="access denied"):
        reader.targets(TargetQuery(entity="other"), allowed_entities=frozenset({"discussion"}))


def test_membership_snapshot_bounds_ties_backfills_and_aliases(database: Database) -> None:
    """Later publications cannot enter a sweep even with older or equal observation times."""
    fixture = TrackingFixture(database)
    for hours, count in ((0, 0), (2, 20), (1, 10), (2, None)):
        collection = fixture.collection(run_start=NOW + timedelta(hours=hours), empty=True)
        collection.completion.metadata.member_count = count
        fixture.publish(collection)
    reader = TargetObservations(database)
    request = TargetHistoryQuery(
        entity="discussion",
        target=fixture.scope.target.rstrip("/"),
        page_size=1,
        since=NOW + timedelta(hours=1),
        until=NOW + timedelta(hours=3),
    )
    first = reader.history(request)
    assert first.target == fixture.scope.target and first.observations[0].member_count is None
    for hours in (1, 2, 3):
        collection = fixture.collection(run_start=NOW + timedelta(hours=hours), empty=True)
        collection.completion.metadata.member_count = 999
        fixture.publish(collection)
    second = reader.history(request.model_copy(update={"cursor": first.next_cursor}))
    third = reader.history(request.model_copy(update={"cursor": second.next_cursor}))
    assert [item.member_count for page in (first, second, third) for item in page.observations] == [
        None,
        20,
        10,
    ]
    assert first.snapshot_publication == third.snapshot_publication
    assert third.next_cursor is None
    assert reader.history(request).observations[0].member_count == 999
    with pytest.raises(ConfigurationError, match="permissions"):
        reader.history(
            request.model_copy(
                update={"cursor": first.next_cursor, "until": NOW + timedelta(hours=4)}
            )
        )
    with pytest.raises(ConfigurationError, match="cursor"):
        reader.history(request.model_copy(update={"cursor": "invalid"}))
    with pytest.raises(ValidationError, match="since must precede"):
        TargetHistoryQuery(entity="discussion", target=fixture.scope.target, since=NOW, until=NOW)


def test_record_targets_current_metadata_filters_and_response_bounds(database: Database) -> None:
    """Enrich context once, intersect other filters, and count full metadata in byte limits."""
    fixture = TrackingFixture(database)
    publication = fixture.publish(fixture.collection())
    other = TrackingFixture(database, entity="other")
    other.publish(other.collection())
    reader = RecordQueries(database)
    identity = TargetIdentity(entity="discussion", target=fixture.scope.target.rstrip("/"))
    request = RecordQuery(targets=[identity], page_size=1)
    first = reader.query(request)
    collection = fixture.collection(run_start=NOW + timedelta(hours=1), empty=True)
    collection.completion.metadata.name = "Renamed community"
    collection.completion.metadata.description = "x" * 5000
    collection.completion.metadata.member_count = 0
    fixture.publish(collection)
    second = reader.query(request.model_copy(update={"cursor": first.next_cursor}))
    assert second.total_matches == 2 and second.snapshot_publication == first.snapshot_publication
    assert second.target_metadata[0].name == "Renamed community"
    assert second.target_metadata[0].member_count == 0
    assert second.target_metadata[0].last_observed_at == NOW + timedelta(hours=1)
    context = reader.query(
        RecordQuery(record_ids=[publication.record_ids[1]], mode="new_in_context")
    )
    assert len(context.records) == 2 and len(context.target_metadata) == 1
    assert len(reader.query(RecordQuery()).target_metadata) == 2
    assert reader.query(RecordQuery(targets=[identity], entities=["other"])).total_matches == 0
    assert reader.query(RecordQuery(targets=[identity], profile="missing")).target_metadata == []
    with pytest.raises(AudreError, match="byte limit"):
        reader.query(RecordQuery(targets=[identity], max_response_bytes=5000))
    with pytest.raises(AudreError, match="byte limit"):
        TargetObservations(database).targets(
            TargetQuery(entity="discussion", max_response_bytes=1024)
        )
    with pytest.raises(ConfigurationError, match="permissions"):
        reader.query(request.model_copy(update={"cursor": first.next_cursor, "targets": []}))


def test_target_authorization_and_cursor_principal_revocation(database: Database) -> None:
    """Every lookup and continuation rechecks grants; accounts cannot exchange cursors."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    users = UserService(database, setup.paths.config_dir)
    for name in ("alice", "bob"):
        users.add(name, "private-fixture-password")
        users.grant(name, "reddit_subreddits")
    alice = users.authenticate("alice", "private-fixture-password")
    bob = users.authenticate("bob", "private-fixture-password")
    assert alice is not None and bob is not None
    for entity, community in (
        ("reddit_subreddits", "alpha"),
        ("reddit_subreddits", "beta"),
        ("facebook_groups", "alpha"),
    ):
        fixture = TrackingFixture(database, entity=entity, community=community)
        fixture.publish(fixture.collection())
        fixture.publish(fixture.collection(run_start=NOW + timedelta(hours=1), empty=True))
    reader = AuthorizedObservation(users)
    targets = TargetQuery(entity="reddit_subreddits", page_size=1)
    first = reader.targets(alice, targets)
    target_cursor = targets.model_copy(update={"cursor": first.next_cursor})
    history = TargetHistoryQuery(
        entity="reddit_subreddits", target=first.targets[0].target, page_size=1
    )
    page = reader.target_history(alice, history)
    history_cursor = history.model_copy(update={"cursor": page.next_cursor})
    records = RecordQuery(page_size=1)
    record_page = reader.records(alice, records)
    record_cursor = records.model_copy(update={"cursor": record_page.next_cursor})
    assert {info.entity for info in record_page.target_metadata} == {"reddit_subreddits"}
    with pytest.raises(ConfigurationError, match="permissions"):
        reader.targets(bob, target_cursor)
    with pytest.raises(ConfigurationError, match="permissions"):
        reader.target_history(bob, history_cursor)
    with pytest.raises(ConfigurationError, match="permissions"):
        reader.records(bob, record_cursor)
    with pytest.raises(AuthorizationDenied):
        reader.targets(alice, TargetQuery(entity="facebook_groups", search="alpha"))
    with pytest.raises(AuthorizationDenied):
        reader.target_history(
            alice, TargetHistoryQuery(entity="facebook_groups", target=history.target)
        )
    with pytest.raises(AuthorizationDenied):
        reader.records(
            alice,
            RecordQuery(targets=[TargetIdentity(entity="facebook_groups", target=history.target)]),
        )
    users.grant("alice", "facebook_groups")
    with pytest.raises(ConfigurationError, match="permissions"):
        reader.targets(alice, target_cursor)
    users.revoke("alice", "reddit_subreddits")
    with pytest.raises(AuthorizationDenied):
        reader.targets(alice, target_cursor)
    with pytest.raises(AuthorizationDenied):
        reader.target_history(alice, history_cursor)
    users.change_password("bob", "different-private-password")
    with pytest.raises(AuthorizationDenied):
        reader.targets(bob, targets)
