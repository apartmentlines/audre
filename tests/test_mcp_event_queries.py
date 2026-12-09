"""Verify discovered MCP schemas, bounded historical reads and scoped continuations."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete

from audre.config.initialize import Initializer
from audre.cli.presentation import HumanOutput
from audre.config.paths import PathResolver
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.notifications import NotificationClient
from audre.diagnostics.queries import DiagnosticQueries
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.stream import EventStream
from audre.domain.contracts import Event, JsonObject, Outcome
from audre.domain.errors import ConfigurationError
from audre.domain.event_queries import EventQuery, StatusQuery
from audre.domain.severity import SeverityName
from audre.mcp.address import ServiceAddress
from audre.mcp.observations import ObservationTools
from audre.mcp.transport import ObservationTransport
from audre.storage.database import Database
from audre.storage.tables import EventRow
from audre.users.observation import AuthorizedObservation
from audre.users.service import UserService
from .test_mcp_transport import HTTPServer, MCPClient


def test_actual_mcp_discovery_paging_resume_filters_and_no_subscription(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """History requests need no notification connection, including empty catch-up calls."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    server = HTTPServer()
    setup.settings.mcp.port = server.port
    address = ServiceAddress.resolve(setup.settings.mcp, no_auth=True)
    writer = EventWriter(database, SecretRedactor())
    for index in range(4):
        writer.emit(
            Event(
                occurred_at=datetime.now(UTC),
                severity="warning",
                operation="step.completed",
                message=str(index),
                site="reddit",
                step="collect",
                entities=["reddit_subreddits"],
            )
        )
    server.start(
        ObservationTransport(address, ObservationTools(setup, database, no_auth=True)).application()
    )

    def unavailable(*args: object) -> None:
        del args
        raise AssertionError("MCP history must not connect to the notification service")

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
            schema = listing["events"]["inputSchema"]
            properties = schema["$defs"]["EventQuery"]["properties"]
            assert {
                "profiles",
                "plans",
                "steps",
                "sites",
                "operations",
                "categories",
                "outcomes",
                "severity",
                "tail",
                "cursor",
                "resume",
            } <= set(properties)
            assert not {"follow", "wait", "after_event_id"} & set(properties)
            assert listing["events"]["annotations"]["readOnlyHint"]
            assert "notices" in str(listing["events"]["outputSchema"])
            filters = {"sites": ["reddit"], "operations": ["step.completed"], "severity": "warn"}
            with monkeypatch.context() as patch:
                patch.setattr(NotificationClient, "connect", unavailable)
                first = client.call("events", {"query": filters | {"tail": "all", "page_size": 2}})[
                    "structuredContent"
                ]
                assert (
                    len(first["events"]) == 2
                    and first["next_cursor"]
                    and first["resume_cursor"] is None
                )
                second = client.call(
                    "events", {"query": filters | {"cursor": first["next_cursor"]}}
                )["structuredContent"]
                assert [event["message"] for event in first["events"] + second["events"]] == [
                    "0",
                    "1",
                    "2",
                    "3",
                ]
                empty = client.call(
                    "events", {"query": filters | {"resume": second["resume_cursor"]}}
                )["structuredContent"]
                assert empty["events"] == [] and empty["resume_cursor"]
                assert client.call("events", {"query": {"follow": True}})["isError"]
                assert client.call("status", {"query": {"severity": "error"}})["isError"]
            writer.emit(
                Event(
                    occurred_at=datetime.now(UTC),
                    severity="error",
                    operation="step.completed",
                    message="later",
                    site="reddit",
                )
            )
            later = client.call("events", {"query": filters | {"resume": empty["resume_cursor"]}})[
                "structuredContent"
            ]
            assert [event["message"] for event in later["events"]] == ["later"]
    finally:
        server.close()


def test_authorized_cursor_principal_revocation_metadata_and_inaccessible_ids(
    database: Database,
) -> None:
    """Continuations reauthorize, never transfer between accounts, and scope gap notices."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    users = UserService(database, setup.paths.config_dir)
    for name in ("alice", "bob"):
        users.add(name, f"private-{name}-password")
        users.grant(name, "reddit_subreddits")
    alice = users.authenticate("alice", "private-alice-password")
    bob = users.authenticate("bob", "private-bob-password")
    assert alice is not None and bob is not None
    observation = AuthorizedObservation(users)
    writer = EventWriter(database, SecretRedactor())
    hidden = writer.append(
        Event(
            occurred_at=datetime.now(UTC),
            severity="error",
            operation="private",
            message="hidden",
            entities=["facebook_groups"],
        )
    )
    assert hidden is not None
    with database.transaction() as session:
        EventStream.record_deletions(session, [hidden])
        session.execute(delete(EventRow).where(EventRow.id == hidden))
    writer.emit(
        Event(
            occurred_at=datetime.now(UTC),
            severity="info",
            operation="mixed.private",
            message="hidden shared",
            entities=["reddit_subreddits", "facebook_groups"],
            details={"hidden": True},
        )
    )
    first = observation.events(alice, EventQuery(tail="all"))
    assert first.notices == [] and first.events[0]["restricted_details"]
    assert "hidden" not in first.model_dump_json()
    assert not observation.events(alice, EventQuery(operations=["mixed.private"])).events
    assert observation.events(alice, EventQuery(operations=["event.scoped"])).events
    for request in (EventQuery(run_id=uuid4()), EventQuery(attempt_id=uuid4())):
        result = observation.events(alice, request)
        assert result.events == [] and result.notices == []
    with pytest.raises(ConfigurationError, match="cursor"):
        observation.events(bob, EventQuery(resume=first.resume_cursor))
    users.revoke("alice", "reddit_subreddits")
    with pytest.raises(ConfigurationError, match="cursor"):
        observation.events(alice, EventQuery(resume=first.resume_cursor))


def test_status_uses_current_state_without_events_and_scopes_evidence(database: Database) -> None:
    """Recording thresholds cannot erase execution state or make old events current."""
    writer = EventWriter(database, SecretRedactor(), "error")
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("default", "synthetic", 1, "test", "owner", now)
    attempt = lifecycle.start_attempt(run, "collect", ["visible"], now)
    lifecycle.transition(
        Event(
            occurred_at=now,
            severity="info",
            operation="attempt.completed",
            message="done",
            run_id=run.id,
            attempt_id=attempt.id,
            outcome=Outcome.SUCCEEDED,
            entities=["visible"],
        )
    )
    queries = DiagnosticQueries(database)
    summary = queries.status(
        StatusQuery(run_id=run.id.value, outcomes=[Outcome.SUCCEEDED]),
        allowed_entities=frozenset({"visible"}),
    )[0]
    assert summary["attempts"] and summary["notices"]
    assert summary["warning_count"] == 0 and summary["error_count"] == 0
    assert summary["latest_event"] is None and summary["latest_error"] is None
    assert summary["latest_activity"] is None
    for detailed in (False, True):
        rendered = "\n".join(HumanOutput.lines({"runs": [summary]}, detailed=detailed))
        assert "Evidence notice (recording_level)" in rendered
        if detailed:
            assert "No retained event evidence." in rendered
    assert (
        queries.status(StatusQuery(run_id=run.id.value), allowed_entities=frozenset({"hidden"}))
        == []
    )
    assert queries.status(StatusQuery(until=now)) == []
    assert queries.status(StatusQuery(since=now))


def test_targeted_status_projects_mixed_activity_and_error(database: Database) -> None:
    """Expanded status cannot expose mixed-context event messages to a scoped reader."""
    writer = EventWriter(database, SecretRedactor())
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("default", "synthetic", 1, "test", "owner", now)
    attempt = lifecycle.start_attempt(run, "collect", ["visible", "hidden"], now)
    writer.emit(
        Event(
            occurred_at=now,
            severity="error",
            operation="private.failure",
            message="secret failure",
            details={"private": "secret detail"},
            run_id=run.id,
            attempt_id=attempt.id,
            entities=["visible", "hidden"],
        )
    )
    queries = DiagnosticQueries(database)
    scoped = queries.status(
        StatusQuery(run_id=run.id.value), allowed_entities=frozenset({"visible"})
    )[0]
    assert "secret failure" not in str(scoped)
    assert "secret detail" not in str(scoped)
    assert "private.failure" not in str(scoped)
    assert scoped["latest_error"] and isinstance(scoped["latest_error"], dict)
    assert scoped["latest_error"]["operation"] == "event.scoped"
    local = queries.status(StatusQuery(attempt_id=attempt.id.value))[0]
    assert isinstance(local["latest_error"], dict)
    assert local["latest_error"]["message"] == "secret failure"


def test_status_activity_retains_counts_despite_later_browser_debug_events(
    database: Database,
) -> None:
    """Progress consumers get useful scoped evidence without losing raw diagnostic recency."""
    writer = EventWriter(database, SecretRedactor())
    lifecycle = AuditLifecycle(writer)
    now = datetime.now(UTC)
    run = lifecycle.start_run("default", "synthetic", 1, "test", "owner", now)
    attempt = lifecycle.start_attempt(run, "collect", ["visible"], now)
    details: JsonObject = {"pass": "comments", "count_scope": "target_observed", "records": 505}
    events: list[tuple[SeverityName, str, str, JsonObject]] = [
        ("info", "Collection progress", "collection.progress", details),
        ("debug", "Browser pacing wait", "browser.wait", {}),
    ]
    for severity, message, operation, payload in events:
        writer.emit(
            Event(
                occurred_at=now,
                severity=severity,
                operation=operation,
                message=message,
                details=payload,
                run_id=run.id,
                attempt_id=attempt.id,
                entities=["visible"],
            )
        )
    summary = DiagnosticQueries(database).status(
        StatusQuery(run_id=run.id.value), allowed_entities=frozenset({"visible"})
    )[0]
    latest = summary["latest_event"]
    activity = summary["latest_activity"]
    assert isinstance(latest, dict) and latest["message"] == "Browser pacing wait"
    assert isinstance(activity, dict) and activity["message"] == "Collection progress"
    assert activity["details"] == details
    assert activity["occurred_at"] == now.isoformat()
