"""Verify search integration at collection, CLI, MCP and web boundaries."""

from __future__ import annotations

from typing import NoReturn
from meilisearch import Client

import asyncio
import io
import json
import subprocess
import sys
from pathlib import Path
from threading import get_ident
from typing import cast

import pytest
import httpx
from meilisearch.errors import MeilisearchCommunicationError
from sqlalchemy import select
import tomli_w

from audre.cli.options import InvocationOptions
from audre.cli.shell import AudreShell
from audre.config.credentials import Credentials
from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.domain.contracts import Outcome
from audre.domain.errors import AudreError
from audre.mcp.address import ServiceAddress
from audre.mcp.observations import ObservationTools
from audre.mcp.transport import ObservationTransport
from audre.search.contracts import SearchQuery
from audre.search.service import SearchService
from audre.search.reader import SearchReader
from audre.storage.database import Database
from audre.storage.tables import SearchRecordRow
from audre.users.observation import AuthorizedObservation
from audre.users.service import UserService
from audre.web.app import WebApplication, create_app
from audre.web.service import WebService
from .test_runner import RunnerFixture
from .test_search import SearchFixture
from .test_mcp_transport import HTTPServer, MCPClient


def test_run_survives_search_outage_then_indexes_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    """Successful target publication survives index failure and is repaired without recollection."""
    del monkeypatch
    runner = RunnerFixture()
    try:
        fake = SearchFixture(runner.database)
        runner.service.search.backend = fake.backend
        runner.service.search.writer = fake.writer
        fake.client.get_version.side_effect = MeilisearchCommunicationError("offline")
        result = runner.service.run("default")
        assert result.run.outcome == Outcome.SUCCEEDED
        with runner.database.read() as session:
            states = list(session.scalars(select(SearchRecordRow)))
            assert states and all(state.confirmed is None for state in states)
        fake.client.get_version.side_effect = None
        fake.backend.retry_at = 0
        fake.writer.after_publication()
        fake.index.get_documents.assert_not_called()
        with runner.database.read() as session:
            assert all(
                state.confirmed == state.desired
                for state in session.scalars(select(SearchRecordRow))
            )
        result = runner.service.run("default")
        assert result.run.outcome == Outcome.SUCCEEDED
    finally:
        runner.database.close()


def test_management_cli_and_repl_status_sync_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shared command grammar handles disabled services, nonzero failures, confirmation and success."""
    del tmp_path
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    try:
        output = io.StringIO()
        shell = AudreShell(InvocationOptions(machine=True), stdin=io.StringIO(), stdout=output)
        shell.onecmd_plus_hooks("search status")
        assert shell.command_status == 1
        assert json.loads(output.getvalue())["data"]["remote"] is None
        output.seek(0)
        output.truncate()
        shell.onecmd_plus_hooks("search clear")
        assert shell.command_status == 2 and "--yes" in output.getvalue()
        direct = subprocess.run(
            [sys.executable, "-m", "audre", "search", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert direct.returncode == 1
        assert json.loads(direct.stdout)["data"]["availability"] == "disabled"
        fixture = SearchFixture(database)
        fixture.publication.publish([fixture.publication.record("one")])
        service = SearchService(setup, database, Credentials({}))
        service.backend, service.writer = fixture.backend, fixture.writer

        def selected_search_service(*args: object) -> SearchService:
            """Use the isolated search service for shell commands."""
            del args
            return service

        monkeypatch.setattr("audre.cli.shell.SearchService", selected_search_service)
        for command in ("search sync", "search clear --yes", "search sync"):
            output.seek(0)
            output.truncate()
            shell.onecmd_plus_hooks(command)
            assert shell.command_status == 0, output.getvalue()
        fixture.client.get_version.side_effect = MeilisearchCommunicationError("offline")
        fixture.backend.checked_until = 0
        output.seek(0)
        output.truncate()
        shell.onecmd_plus_hooks("search sync")
        assert shell.command_status == 1
        shell.onecmd_plus_hooks("help search")
        assert shell.command_status == 0
    finally:
        database.close()


def test_mcp_discovery_outage_and_thread_offloading(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Configured tools remain discoverable through outages and synchronous SDK work runs off-loop."""
    setup = PathResolver().resolve()
    setup.settings.meilisearch.enabled = True

    def unavailable_version(self: Client) -> NoReturn:
        """Simulate an unavailable search endpoint."""
        del self
        raise MeilisearchCommunicationError("offline")

    monkeypatch.setattr(
        "audre.search.backend.Client.get_version",
        unavailable_version,
    )
    tools = ObservationTools(setup, database, no_auth=True, credentials=Credentials({}))
    transport = ObservationTransport(
        ServiceAddress.resolve(setup.settings.mcp, no_auth=True), tools
    )
    listed = asyncio.run(transport.server.list_tools())
    assert "search" in {tool.name for tool in listed}
    assert asyncio.run(tools.search(SearchQuery())).availability == "unavailable"
    fake = SearchFixture(database)
    fake.publication.publish([fake.publication.record("one")])
    fake.writer.sync()
    threads: list[int] = []

    def query(text: str, parameters: dict[str, object]) -> dict[str, object]:
        del parameters, text
        threads.append(get_ident())
        return {"hits": list(fake.documents.values()), "estimatedTotalHits": 1}

    fake.index.search.side_effect = query
    tools.search_service.reader = SearchReader(database, fake.backend)
    assert asyncio.run(tools.search(SearchQuery())).hits
    assert threads and threads[0] != get_ident()


def test_current_mcp_grants_and_revocation(database: Database, tmp_path: Path) -> None:
    """Real account grants constrain counts before search and are checked again after backend I/O."""
    fake = SearchFixture(database)
    fake.publication.publish([fake.publication.record("one")])
    fake.writer.sync()
    directory = tmp_path / "entities"
    directory.mkdir()
    (directory / "sample.toml").write_text(
        tomli_w.dumps(fake.publication.entity.model_dump(mode="json", exclude_none=True))
    )
    users = UserService(database, tmp_path)
    users.add("reader", "valid-test-password")
    users.grant("reader", "sample")
    principal = users.authenticate("reader", "valid-test-password")
    assert principal is not None
    authorized = AuthorizedObservation(users)
    reader = SearchReader(database, fake.backend)
    fake.index.search.return_value = {
        "hits": list(fake.documents.values()),
        "estimatedTotalHits": 1,
    }
    assert authorized.search(principal, SearchQuery(), reader).hits

    def revoked(text: str, parameters: dict[str, object]) -> dict[str, object]:
        del parameters, text
        users.revoke("reader", "sample")
        return {"hits": list(fake.documents.values()), "estimatedTotalHits": 1}

    fake.index.search.side_effect = revoked
    with pytest.raises(AudreError, match="Permissions changed"):
        authorized.search(principal, SearchQuery(), reader)
    fake.index.search.reset_mock()
    assert authorized.search(principal, SearchQuery(), reader).estimated_total == 0
    fake.index.search.assert_not_called()


def test_search_tool_over_real_http(database: Database) -> None:
    """Exercise SDK serialization of the new tool and its full ancestor context over HTTP."""
    fake = SearchFixture(database)
    fake.publication.publish(
        [fake.publication.record("parent"), fake.publication.record("child", parent="parent")]
    )
    fake.writer.sync()
    child = list(fake.documents.values())[-1]
    fake.index.search.return_value = {"hits": [child], "estimatedTotalHits": 1}
    listener = HTTPServer()
    setup = PathResolver().resolve()
    setup.settings.mcp.port = listener.port
    tools = ObservationTools(setup, database, no_auth=True, credentials=Credentials({}))
    tools.search_service.backend = fake.backend
    tools.search_service.reader = SearchReader(database, fake.backend)
    transport = ObservationTransport(
        ServiceAddress.resolve(setup.settings.mcp, no_auth=True), tools
    )
    try:
        listener.start(transport.application())
        with httpx.Client(
            base_url=f"http://127.0.0.1:{listener.port}",
            headers={"Accept": "application/json, text/event-stream"},
        ) as http:
            client = MCPClient(http)
            client.initialize()
            result = client.call("search", {"query": {"text": "child", "mode": "new_in_context"}})
            assert not result.get("isError")
            records = result["structuredContent"]["records"]["records"]
            assert [item["is_match"] for item in records] == [False, True]
            assert client.call("search", {"query": {"offset": -1}})["isError"]
    finally:
        listener.close()


def test_web_startup_outage_filters_and_disabled_navigation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Optional search cannot prevent startup or become a write endpoint during an outage."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    database = Database(setup.paths.database_url(setup.settings))
    try:
        app = create_app(database, {})
        assert app.test_client().get("/search", base_url="http://127.0.0.1:8001").status_code == 404
        setup.settings.meilisearch.enabled = True

        def unavailable_version(self: Client) -> NoReturn:
            """Simulate an unavailable search endpoint."""
            del self
            raise MeilisearchCommunicationError("offline")

        monkeypatch.setattr(
            "audre.search.backend.Client.get_version",
            unavailable_version,
        )
        service = WebService(setup, database, credentials=Credentials({}))
        browser = service.app.test_client()
        response = browser.get("/search?text=anything", base_url="http://127.0.0.1:8001")
        assert response.status_code == 200 and b"Search unavailable" in response.data
        for path in (
            "/search?text=x&unknown=y",
            "/search?text=x&text=y",
            "/search?text=x&target=one",
            "/search?text=x&page_size=101",
        ):
            assert browser.get(path, base_url="http://127.0.0.1:8001").status_code == 400
        assert browser.post("/search", base_url="http://127.0.0.1:8001").status_code == 405
        application = cast(WebApplication, service.app.extensions["audre"])
        assert application.search is not None
    finally:
        database.close()
