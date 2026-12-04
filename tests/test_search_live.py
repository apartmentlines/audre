"""Exercise the official SDK against an explicitly selected server using a disposable index."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest
from meilisearch import Client
from sqlalchemy import select

from audre.config.credentials import Credentials
from audre.config.paths import PathResolver
from audre.mcp.observations import ObservationTools
from audre.search.contracts import SearchQuery
from audre.search.service import SearchService
from audre.storage.data import DataService
from audre.storage.database import Database
from audre.storage.tables import RecordRow
from audre.web.app import create_app
from .browse_support import BrowseFixture

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("AUDRE_TEST_MEILI") != "1",
        reason="Set AUDRE_TEST_MEILI=1 to authorize a disposable index on Meilisearch",
    ),
]


@pytest.fixture
def live_search(database: Database) -> Iterator[SearchService]:
    """Delete only the random index assigned to this temporary database, even on failure."""
    setup = PathResolver().resolve()
    setup.settings.meilisearch.enabled = True
    setup.settings.meilisearch.http_address = os.environ.get(
        "AUDRE_TEST_MEILI_URL", "http://localhost:7700"
    )
    credentials = Credentials({"MEILI_MASTER_KEY": os.environ.get("MEILI_MASTER_KEY", "")})
    service = SearchService(setup, database, credentials)
    client = Client(
        setup.settings.meilisearch.http_address, credentials.get("MEILI_MASTER_KEY"), timeout=2
    )
    uid = service.writer.identity()
    assert uid.startswith("audre_")
    try:
        yield service
    finally:
        task = client.delete_index(uid)
        assert client.wait_for_task(task.task_uid, timeout_in_ms=10000).status == "succeeded"


def test_sdk_roundtrip_filters_context_navigation_and_rebuild(
    database: Database, live_search: SearchService
) -> None:
    """Verify full text, actual filters, MCP ancestry, paginated web anchors and remote loss recovery."""
    data = BrowseFixture(database)
    root = data.record("root", content="Aster garden", posted=data.now)
    comments = [
        data.record(
            str(i),
            kind="comment",
            parent=root.source_identity,
            root=root.source_identity,
            posted=data.now + timedelta(minutes=i),
            content=f"Comment {i}",
        )
        for i in range(60)
    ]
    reply = data.record(
        "reply",
        kind="reply",
        parent=comments[-1].source_identity,
        root=root.source_identity,
        posted=data.now + timedelta(hours=2),
        content="Zinnia <script>alert(1)</script>",
    )
    data.publish([root, *comments, reply])
    assert live_search.writer.sync()["indexed"] == 62
    assert live_search.writer.sync()["indexed"] == 0
    result = live_search.reader.query(SearchQuery(text="Zinnia", mode="new_in_context"))
    assert len(result.hits) == 1
    assert result.records is not None
    assert [item.is_match for item in result.records.records] == [False, False, True]
    assert live_search.reader.query(SearchQuery(text="Zinnia", kinds=["post"])).estimated_total == 0
    assert (
        live_search.reader.query(
            SearchQuery(
                text="Zinnia",
                since=data.now,
                until=data.now + timedelta(hours=1),
                time_field="source_posted",
            )
        ).estimated_total
        == 0
    )
    assert (
        live_search.reader.query(SearchQuery(text="Zinnia", entities=["hidden"])).estimated_total
        == 0
    )
    assert (
        live_search.reader.query(
            SearchQuery(text="Zinnia"), allowed_entities=frozenset({"hidden"})
        ).estimated_total
        == 0
    )
    app = create_app(database, data.entities, search=live_search)
    browser = app.test_client()
    response = browser.get("/search?text=Zinnia", base_url="http://127.0.0.1:8001")
    assert response.status_code == 200
    assert b"<script>" not in response.data
    identifier = result.hits[0].record_id
    path = f"/entities/discussion/threads/{identifier}?focus={identifier}"
    assert f"{path}#record-{identifier}".encode() in response.data
    destination = browser.get(path, base_url="http://127.0.0.1:8001")
    assert (
        destination.status_code == 200 and f'id="record-{identifier}"'.encode() in destination.data
    )
    for query in ("Aster", "Comment 0", "Zinnia"):
        matches = live_search.reader.query(SearchQuery(text=query))
        assert matches.hits
        match = matches.hits[0]
        page = browser.get(
            f"/entities/discussion/threads/{match.record_id}?focus={match.record_id}",
            base_url="http://127.0.0.1:8001",
        )
        assert page.status_code == 200 and f'id="record-{match.record_id}"'.encode() in page.data
    setup = PathResolver().resolve()
    tools = ObservationTools(setup, database, no_auth=True, credentials=Credentials({}))
    tools.search_service = live_search
    mcp_result = asyncio.run(tools.search(SearchQuery(text="Zinnia", mode="new_in_context")))
    assert mcp_result == result
    remote_status = live_search.status()["remote"]
    assert isinstance(remote_status, dict) and remote_status["documents"] == 62
    live_search.writer.clear()
    assert not live_search.reader.query(SearchQuery(text="Zinnia")).hits
    assert live_search.writer.sync()["indexed"] == 62
    with database.read() as session:
        record = session.scalar(select(RecordRow).where(RecordRow.id == identifier))
        assert record is not None
    DataService(database).clear("discussion", None, lambda summary: True)
    assert not live_search.reader.query(SearchQuery(text="Zinnia")).hits
    assert live_search.writer.sync()["deleted"] == 62
    data.publish([data.record("automatic", content="Automatically indexed after recovery")])
    live_search.writer.after_publication()
    assert live_search.reader.query(SearchQuery(text="Automatically")).hits
    assert urlsplit(path).path.endswith(str(identifier))
