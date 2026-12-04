"""Exercise local HTTP boundaries and server-rendered browsing with controlled data."""

from __future__ import annotations

from typing import override

from flask import Flask
from sqlalchemy.exc import OperationalError
import pytest
import json
from html.parser import HTMLParser
from urllib.parse import urlsplit

from audre.config.settings import WebSettings
from audre.domain.contracts import PresentationBinding
from audre.domain.errors import ConfigurationError
from audre.storage.database import Database
from audre.web.address import WebAddress
from audre.web.app import create_app
from .browse_support import BrowseFixture
from audre.presentation.contracts import SchemaContext
from audre.presentation.registry import PresentationRegistry
from .test_presentation import BrokenAdapter


@pytest.fixture
def web_data(database: Database) -> BrowseFixture:
    """Share committed, source-independent fixtures across web tests."""
    return BrowseFixture(database)


@pytest.fixture
def app(web_data: BrowseFixture) -> Flask:
    """Compose the application without a listener, profile or credentials."""
    return create_app(web_data.database, web_data.entities)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.1", "localhost", "example.test"])
def test_web_rejects_nonliteral_or_remote_listeners(host: str) -> None:
    """Local serving requires explicit literal loopback addresses at startup."""
    with pytest.raises(ConfigurationError, match="loopback"):
        WebAddress.resolve(WebSettings(listen_address=host))


def test_ipv6_address_formats_a_usable_origin() -> None:
    """IPv6 origin syntax is correct without claiming IPv6 socket availability."""
    assert WebAddress.resolve(WebSettings(listen_address="::1")).origin == "http://[::1]:8001"


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example:8001"},
        {"Host": "localhost:80"},
        {"Origin": "null"},
        {"Origin": "http://evil.example:8001"},
        {"Origin": "http://localhost:8002"},
        {"Origin": "http://u:p@localhost:8001"},
        {"Origin": "http://localhost:8001/path"},
        {"Host": "evil.example:8001", "X-Forwarded-Host": "localhost:8001"},
    ],
)
def test_host_origin_boundary(app: Flask, headers: dict[str, str]) -> None:
    """Hostile host/origin values fail before data access, regardless of proxy hints."""
    response = app.test_client().get("/missing", base_url="http://127.0.0.1:8001", headers=headers)
    assert response.status_code == 400
    assert b"local requests only" in response.data
    assert response.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_local_navigation_and_read_only_methods(app: Flask) -> None:
    """Normal local navigation needs no Origin; data-changing methods are absent."""
    client = app.test_client()
    assert client.get("/missing", base_url="http://localhost:8001").status_code == 404
    assert (
        client.get(
            "/missing",
            base_url="http://127.0.0.1:8001",
            headers={"Origin": "http://localhost:8001"},
        ).status_code
        == 404
    )
    assert client.post("/", base_url="http://127.0.0.1:8001").status_code == 405
    assert (
        not app.debug
        and "Access-Control-Allow-Origin"
        not in client.get("/", base_url="http://localhost:8001").headers
    )


def test_unknown_configured_source_fails_before_serving(web_data: BrowseFixture) -> None:
    """Unknown registered names fail at composition, never become silent generic fallback."""
    web_data.entity.presentation = PresentationBinding(site="unknown")
    with pytest.raises(ConfigurationError, match="Unknown presentation site"):
        create_app(web_data.database, web_data.entities)


def test_database_failures_are_safe_errors(app: Flask, caplog: pytest.LogCaptureFixture) -> None:
    """SQL errors do not appear as empty data or disclose raw connection details."""

    def fail() -> str:
        """Simulate a database read with sensitive raw exception details."""
        raise OperationalError("secret sql", {}, Exception("secret-password /private/path"))

    app.add_url_rule("/failure", view_func=fail)
    response = app.test_client().get("/failure", base_url="http://localhost:8001")
    assert response.status_code == 503
    assert b"temporarily unavailable" in response.data
    assert "secret" not in response.text and "secret" not in caplog.text


def test_html_response_limit_is_enforced(web_data: BrowseFixture) -> None:
    """An unexpectedly large rendered response becomes a bounded corrective page."""
    app = create_app(web_data.database, web_data.entities, WebSettings(max_response_bytes=65536))
    app.add_url_rule("/large", view_func=lambda: "x" * 100000)
    response = app.test_client().get("/large", base_url="http://localhost:8001")
    assert response.status_code == 413 and len(response.data) < 65536
    assert b"Reduce page size" in response.data


def test_entity_feed_filters_headers_and_escaping(web_data: BrowseFixture) -> None:
    """Collected text is escaped and all-time header scope differs from filtered matches."""
    record = web_data.record("post", content='<script>alert("bad")</script>', posted=web_data.now)
    record.payload["author"] = {"name": "<b>Alice</b>", "url": "javascript:alert(1)"}
    record.source_url = "javascript:alert(2)"
    web_data.publish([record, web_data.record("unknown")])
    app = create_app(web_data.database, web_data.entities)
    client = app.test_client()
    response = client.get(
        "/entities/discussion?view=chronological&since=2026-01-10&until=2026-01-11",
        base_url="http://localhost:8001",
    )
    assert response.status_code == 200
    assert "All-time collection" in response.text and "1 matching records" in response.text
    assert "Unknown source dates are excluded" in response.text
    assert "&lt;script&gt;" in response.text and "<script>" not in response.text
    assert "&lt;b&gt;Alice&lt;/b&gt;" in response.text and 'href="javascript:' not in response.text
    assert "First published" in response.text and "Content changed" in response.text
    assert 'aria-current="page"' in response.text and "2026-01-10 00:00:00 UTC" in response.text
    assert 'name="cursor"' not in response.text


@pytest.mark.parametrize(
    "query",
    [
        "page_size=0",
        "since=not-a-date",
        "since=2026-01-01T01:00:00",
        "order=wrong",
        "page_size=1&page_size=2",
        "unknown=value",
        "since=2026-02-01&until=2026-01-01",
    ],
)
def test_invalid_filters_have_corrective_form(app: Flask, query: str) -> None:
    """Invalid filters return actionable forms rather than exposing parser tracebacks."""
    response = app.test_client().get(
        f"/entities/discussion?{query}", base_url="http://localhost:8001"
    )
    assert response.status_code == 400 and "Invalid filters" in response.text
    assert '<form method="get"' in response.text and "Reset filters" in response.text


def test_configured_empty_stored_only_and_empty_installation(web_data: BrowseFixture) -> None:
    """Catalog navigation includes empty configuration and stored data without guesses."""
    empty = web_data.entity.model_copy(
        update={"name": "empty", "display_name": "A configured empty entity"}
    )
    web_data.publish([web_data.record("post")])
    app = create_app(web_data.database, {"empty": empty})
    client = app.test_client()
    root = client.get("/", base_url="http://localhost:8001")
    assert root.status_code == 302 and root.headers["Location"] == "/entities/empty"
    response = client.get("/entities/empty", base_url="http://localhost:8001")
    assert (
        response.status_code == 200
        and "No matching records" in response.text
        and "discussion" in response.text
    )
    stored = client.get("/entities/discussion?view=chronological", base_url="http://localhost:8001")
    assert (
        stored.status_code == 200
        and "Collected fields" in stored.text
        and "Unclassified" in stored.text
    )
    assert client.get("/entities/missing", base_url="http://localhost:8001").status_code == 404


class Links(HTMLParser):
    """Extract actual generated links rather than guessing endpoint query composition."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.links: list[str] = []
        self.feed(html)

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Collect anchor destinations with HTML entities decoded by the parser."""
        if tag == "a":
            self.links.extend(value for key, value in attrs if key == "href" and value is not None)


def test_feed_to_focused_thread_preserves_back_filters(web_data: BrowseFixture) -> None:
    """Real feed links locate distant descendants and retain an unrestricted thread view."""
    records = [web_data.record("root")]
    records.extend(
        web_data.record(
            str(index), kind="comment", parent=web_data.identity("root"), posted=web_data.now
        )
        for index in range(60)
    )
    web_data.publish(records)
    client = create_app(web_data.database, web_data.entities).test_client()
    response = client.get(
        "/entities/discussion?view=chronological&since=2026-01-10&until=2026-01-11&order=asc&page_size=1",
        base_url="http://localhost:8001",
    )
    assert response.status_code == 200
    thread_link = next(
        link for link in Links(response.text).links if "/threads/2?" in link and "focus=2" in link
    )
    focused = client.get(thread_link, base_url="http://localhost:8001")
    assert focused.status_code == 200 and 'id="record-2"' in focused.text
    assert (
        "Focused record" in focused.text and "All collected records in this thread" in focused.text
    )
    assert "60 matching descendants" in focused.text
    assert any(
        "since=2026-01-10" in link
        and "until=2026-01-11" in link
        and urlsplit(link).path == "/entities/discussion"
        for link in Links(focused.text).links
    )
    assert '<details class="reply-content" open>' in focused.text
    assert (
        client.get(
            "/entities/discussion/threads/1?focus=999", base_url="http://localhost:8001"
        ).status_code
        == 404
    )


def test_stale_cursor_has_explicit_refresh_link(web_data: BrowseFixture) -> None:
    """Entity publication changes return 409 instead of silently starting over."""
    web_data.publish([web_data.record("a"), web_data.record("b")])
    client = create_app(web_data.database, web_data.entities).test_client()
    response = client.get(
        "/entities/discussion?view=chronological&page_size=1", base_url="http://localhost:8001"
    )
    next_link = next(link for link in Links(response.text).links if "cursor=" in link)
    web_data.publish([web_data.record("a")])
    stale = client.get(next_link, base_url="http://localhost:8001")
    assert stale.status_code == 409 and "Data changed while browsing" in stale.text
    assert all("cursor=" not in link for link in Links(stale.text).links)


def test_large_payload_is_readable_and_downloadable(web_data: BrowseFixture) -> None:
    """One oversized body leaves its list usable and complete bytes remain inspectable."""
    content = "<script>é & secret-looking text</script>" * 10000
    web_data.publish([web_data.record("large", content=content)])
    client = create_app(
        web_data.database, web_data.entities, WebSettings(max_response_bytes=65536)
    ).test_client()
    feed = client.get("/entities/discussion", base_url="http://localhost:8001")
    assert feed.status_code == 200 and len(feed.data) <= 65536
    assert "Text preview" in feed.text and "<script>" not in feed.text
    detail = client.get("/entities/discussion/records/1", base_url="http://localhost:8001")
    assert detail.status_code == 200 and "Download complete JSON" in detail.text
    complete = client.get("/entities/discussion/records/1/data", base_url="http://localhost:8001")
    assert (
        complete.status_code == 200
        and json.loads(complete.data)["record"]["payload"]["content"] == content
    )
    assert complete.headers["Content-Disposition"] == 'attachment; filename="audre-record-1.json"'
    assert complete.headers["Cache-Control"] == "no-store"


def test_empty_installation_has_a_useful_start(database: Database) -> None:
    """An installation without configured or stored entities is a valid local reader."""
    response = create_app(database, {}).test_client().get("/", base_url="http://localhost:8001")
    assert response.status_code == 200 and "No entities are configured or stored" in response.text


class FailingSourceAdapter(BrokenAdapter):
    """Exercise isolated adapter failure through actual HTML routes."""

    @override
    def supports(self, schema: SchemaContext) -> bool:
        """Claim support so the intentionally failing presenter is invoked."""
        return True


def test_schema_snapshots_overrides_and_failed_formatters_on_routes(
    web_data: BrowseFixture,
) -> None:
    """Different stored versions retain meaning while configuration selects only presentation."""
    web_data.publish([web_data.record("supported", content="Historical source text")])
    web_data.entity.schema_version = "4"
    web_data.publish([web_data.record("unsupported", content="New schema text")])
    app = create_app(web_data.database, web_data.entities)
    response = app.test_client().get(
        "/entities/discussion?view=chronological", base_url="http://localhost:8001"
    )
    assert response.status_code == 200 and "Historical source text" in response.text
    assert "Generic display for this schema" in response.text and "Unclassified" in response.text
    registry = PresentationRegistry.builtins()
    registry.adapters.register("broken", FailingSourceAdapter())
    web_data.entity.presentation = PresentationBinding(site="facebook", adapter="broken")
    app = create_app(web_data.database, web_data.entities, registry=registry)
    failed = app.test_client().get("/entities/discussion", base_url="http://localhost:8001")
    assert failed.status_code == 200 and "source formatter unavailable" in failed.text
    assert "secret payload content" not in failed.text and "Historical source text" in failed.text


def test_context_limit_offers_smaller_page_and_direct_inspection(web_data: BrowseFixture) -> None:
    """A deep thread error keeps the original record inspectable without missing ancestors."""
    records = [web_data.record("root")]
    parent = records[0].source_identity
    for index in range(200):
        record = web_data.record(str(index), kind="comment", parent=parent)
        records.append(record)
        parent = record.source_identity
    web_data.publish(records)
    client = create_app(
        web_data.database, web_data.entities, WebSettings(max_context_records=200)
    ).test_client()
    response = client.get("/entities/discussion?page_size=1", base_url="http://localhost:8001")
    assert response.status_code == 422
    assert "Use a smaller page" in response.text and "Inspect record" in response.text
    detail = next(link for link in Links(response.text).links if "/records/201" in link)
    assert client.get(detail, base_url="http://localhost:8001").status_code == 200
