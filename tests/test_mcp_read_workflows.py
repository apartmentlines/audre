"""Exercise integrated read-only client workflows over the real HTTP MCP transport."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx

from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.mcp.address import ServiceAddress
from audre.mcp.observations import ObservationTools
from audre.mcp.transport import ObservationTransport
from audre.storage.database import Database
from test_mcp_transport import HTTPServer, MCPClient
from test_retrieval_tracking import TrackingFixture


def test_discover_threads_and_target_diagnostics(database: Database) -> None:
    """A client discovers identities, reads a thread and drains target-specific attempt states."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    fixture = TrackingFixture(database)
    fixture.publish(fixture.collection())
    writer = EventWriter(database, SecretRedactor())
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("default", "test", 1, "test", "owner", now)
    for _ in range(3):
        lifecycle.start_attempt(run, "collect", ["discussion"], now, target=fixture.scope.target)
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
            initialized = client.initialize()
            for name in (
                "entities",
                "schemas",
                "targets",
                "records",
                "analytics",
                "target_history",
                "status",
                "events",
                "evidence",
            ):
                assert name in initialized["instructions"]
            listing = {
                tool["name"]: tool
                for tool in client.request("tools/list").json()["result"]["tools"]
            }
            assert set(listing) == {
                "entities",
                "schemas",
                "targets",
                "records",
                "analytics",
                "target_history",
                "status",
                "events",
                "evidence",
            }
            assert all(tool["annotations"]["readOnlyHint"] for tool in listing.values())
            for tool, phrases in {
                "records": ["thread", "chronological", "next_after_publication", "is_match=false"],
                "status": ["next_attempt_cursor", "next_cursor", "attempt_page_size"],
                "analytics": ["null", "next_feed_cursor", "coverage"],
                "evidence": ["artifact", "ownership", "unavailable"],
            }.items():
                for phrase in phrases:
                    assert phrase in listing[tool]["description"].lower()
            assert "next_attempt_cursor" in str(listing["status"]["outputSchema"])
            assert "last_completed_run" in str(listing["analytics"]["outputSchema"])
            assert "base64" in str(listing["evidence"]["outputSchema"])
            info = client.call("targets", {"query": {"entity": "discussion"}})["structuredContent"][
                "targets"
            ][0]
            selection = {"entity": info["entity"], "target": info["target"]}
            records = client.call("records", {"query": {"targets": [selection], "order": "asc"}})[
                "structuredContent"
            ]
            member = records["records"][-1]["record"]["id"]
            thread = client.call(
                "records", {"query": {"thread": selection | {"record_id": member}}}
            )["structuredContent"]
            assert thread["total_matches"] == 2
            events = client.call("events", {"query": {"targets": [selection], "tail": "all"}})[
                "structuredContent"
            ]
            assert len(events["events"]) == 3
            query = {"targets": [selection], "attempt_page_size": 1}
            first = client.call("status", {"query": query})["structuredContent"]
            assert first["runs"][0]["attempt_count"] == 3
            seen = set()
            row = first["runs"][0]
            while True:
                assert len(row["attempts"]) == 1
                seen.add(row["attempts"][0]["id"])
                token = row["next_attempt_cursor"]
                if token is None:
                    break
                row = client.call("status", {"query": query | {"attempt_cursor": token}})[
                    "structuredContent"
                ]["runs"][0]
            assert len(seen) == 3
    finally:
        server.close()
