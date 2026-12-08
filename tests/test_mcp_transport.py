"""Exercise observation-only MCP over a real loopback HTTP listener."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
import socket
import subprocess
import sys
import base64
import logging
from hashlib import sha256
from importlib.resources import files
import re
from threading import Event, Thread
from time import monotonic
from typing import Any
from uuid import uuid4
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from playwright.sync_api import Page, Route, sync_playwright
from sqlalchemy import func, select
from starlette.applications import Starlette
from starlette.testclient import TestClient
import uvicorn

from audre.config.entities import EntityLoader
from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.config.initialize import Initializer
from audre.config.paths import DirectoryOverrides, PathResolver
from audre.config.settings import MCPSettings
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import AttemptId, CollectedRecord, Event as DiagnosticEvent, RunId
from audre.domain.errors import ConfigurationError
from audre.mcp.address import ServiceAddress
from audre.mcp.observations import ObservationTools
from audre.mcp.transport import ObservationTransport, RequestBoundary
from audre.mcp.service import MCPService
from audre.storage.database import Database
from audre.storage.publication import PublicationContext, Publisher
from audre.storage.tables import (
    OAuthClientRow,
    OAuthCodeRow,
    OAuthTokenRow,
    RunRow,
    ServiceSecretRow,
    UserRow,
)
from audre.mcp.oauth_store import OAuthStore
from audre.users.service import UserService


@pytest.mark.parametrize("host, status", [("audre.example", 404), ("other.example", 403)])
@pytest.mark.parametrize(
    "path, logged_path",
    [
        ("/.well-known/openid-configuration", "/.well-known/openid-configuration"),
        ("/caf%C3%A9/%0A%0D%1B%7F%E2%80%AE", "/café/\\n\\r\\x1b\\x7f\\u202e"),
        ("/" + "a" * 3000, "/" + "a" * 2033 + "...[truncated]"),
        ("/" + "%0A" * 1500, "/" + "\\n" * 1016 + "\\...[truncated]"),
    ],
)
def test_request_logs_identify_paths_without_request_secrets(
    caplog: pytest.LogCaptureFixture, host: str, status: int, path: str, logged_path: str
) -> None:
    """Expose unknown and rejected paths while bounding logs and excluding request credentials."""
    address = ServiceAddress.resolve(
        MCPSettings(public_base_url="https://audre.example"), no_auth=False
    )
    app = Starlette()
    app.add_middleware(RequestBoundary, address=address)
    with TestClient(app, base_url="https://audre.example") as client:
        response = client.post(
            path + "?code=private-code&state=private-state",
            headers={
                "Host": host,
                "Authorization": "Bearer private-token",
                "Cookie": "session=private-cookie",
            },
            content="private-body",
        )
    assert response.status_code == status
    messages = [
        record.getMessage() for record in caplog.records if record.name == "audre.mcp.transport"
    ]
    assert len(messages) == 1
    assert f"MCP HTTP POST {logged_path} -> {status}" in messages[0]
    assert messages[0].isprintable()
    assert len(messages[0]) < 2200
    for secret in (
        "private-code",
        "private-state",
        "private-token",
        "private-cookie",
        "private-body",
    ):
        assert secret not in messages[0]


class HTTPServer:
    """Own a real ephemeral listener and stop its ASGI process loop after each test."""

    def __init__(self) -> None:
        self.socket: socket.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.port: int = self.socket.getsockname()[1]
        self.server: uvicorn.Server | None = None
        self.thread: Thread | None = None

    def start(self, app: Starlette) -> None:
        """Wait for verified ASGI startup with a bounded timeout."""
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        self.server = server
        self.thread = Thread(target=server.run, kwargs={"sockets": [self.socket]}, daemon=True)
        self.thread.start()
        deadline = monotonic() + 10
        while not server.started:
            if not self.thread.is_alive() or monotonic() >= deadline:
                raise RuntimeError("HTTP fixture failed to start")
            Event().wait(0.01)

    def close(self) -> None:
        """Shut down the server and release its bound socket even on test failure."""
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(10)
            assert not self.thread.is_alive()
        self.socket.close()


@pytest.fixture
def listener() -> Iterator[HTTPServer]:
    """Keep the real TCP listener isolated from any developer service."""
    server = HTTPServer()
    try:
        yield server
    finally:
        server.close()


class MCPClient:
    """Send actual MCP JSON-RPC over HTTP without fabricating server responses."""

    def __init__(self, client: httpx.Client) -> None:
        self.client: httpx.Client = client
        self.counter: int = 0

    def request(self, method: str, params: dict[str, object] | None = None) -> httpx.Response:
        """Send one uniquely identified MCP request with the negotiated headers."""
        self.counter += 1
        return self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": self.counter, "method": method, "params": params or {}},
        )

    def initialize(self) -> dict[str, Any]:
        """Negotiate with the SDK before inspecting its read tools."""
        response = self.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "audre-integration-test", "version": "1"},
            },
        )
        assert response.status_code == 200, response.text
        self.client.headers["MCP-Protocol-Version"] = response.json()["result"]["protocolVersion"]
        return response.json()["result"]

    def call(self, name: str, arguments: dict[str, object]) -> dict[str, Any]:
        """Invoke a tool and expose its actual structured JSON-RPC response."""
        response = self.request("tools/call", {"name": name, "arguments": arguments})
        assert response.status_code == 200, response.text
        return response.json()["result"]


class OAuthFlow:
    """Exercise real Authlib endpoints as a public PKCE client through a simulated ingress."""

    def __init__(self, http: httpx.Client, auth_method: str = "none") -> None:
        self.http: httpx.Client = http
        self.verifier: str = "a" * 64
        registration = http.post(
            "/register",
            json={
                "client_name": "Fixture reader",
                "redirect_uris": ["https://client.example/callback"],
                "token_endpoint_auth_method": auth_method,
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "scope": "audre:read",
            },
        )
        assert registration.status_code == 201, registration.text
        self.client_id: str = registration.json()["client_id"]
        self.client_secret: str | None = registration.json().get("client_secret")

    def parameters(self) -> dict[str, str]:
        """Construct a valid consent request for focused rejection checks."""
        return {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": "https://client.example/callback",
            "scope": "audre:read",
            "state": "fixture-state",
            "resource": "https://audre.example/mcp",
            "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(sha256(self.verifier.encode()).digest())
            .rstrip(b"=")
            .decode(),
        }

    def submit(self, username: str, password: str) -> httpx.Response:
        """Submit the real consent form with its signed session and CSRF token."""
        parameters = self.parameters()
        page = self.http.get("/authorize", params=parameters)
        assert page.status_code == 200, page.text
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)
        assert csrf is not None
        cookie = page.headers["set-cookie"].split(";", 1)[0]
        assert "Secure" in page.headers["set-cookie"] and "HttpOnly" in page.headers["set-cookie"]
        response = self.http.post(
            "/authorize",
            params=parameters,
            headers={"Cookie": cookie},
            data={
                "csrf": csrf[1],
                "username": username,
                "password": password,
                "decision": "allow",
            },
        )
        return response

    def authorize(self, username: str, password: str) -> str:
        """Require successful consent and return its authorization code."""
        response = self.submit(username, password)
        assert response.status_code == 302, response.text
        result = parse_qs(urlsplit(response.headers["location"]).query)
        assert result["state"] == ["fixture-state"]
        return result["code"][0]

    def exchange(self, code: str, **overrides: str) -> httpx.Response:
        """Exchange a code using explicit resource and S256 proof."""
        return self.http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "client_id": self.client_id,
                "code": code,
                "redirect_uri": "https://client.example/callback",
                "code_verifier": self.verifier,
                "resource": "https://audre.example/mcp",
                **overrides,
            },
        )


class OAuthBrowserIngress:
    """Forward real browser HTTPS requests to an isolated HTTP fixture without altering origins."""

    def __init__(self, http: httpx.Client) -> None:
        self.http: httpx.Client = http
        self.form_headers: dict[str, str] = {}

    def route(self, route: Route) -> None:
        """Preserve browser-generated headers and deliver the service's real responses."""
        request = route.request
        url = urlsplit(request.url)
        if url.hostname == "client.example":
            route.fulfill(content_type="text/html", body="<h1>Connection received</h1>")
            return
        if url.hostname != "audre.example":
            route.abort()
            return
        headers = request.all_headers()
        if request.method == "POST" and url.path == "/authorize":
            self.form_headers = headers
        response = self.http.request(
            request.method,
            url.path + ("?" + url.query if url.query else ""),
            headers=headers,
            content=request.post_data_buffer,
        )
        route.fulfill(
            status=response.status_code,
            headers={
                key: value
                for key, value in response.headers.items()
                if key not in {"content-encoding", "transfer-encoding", "content-length"}
            },
            body=response.content,
        )


@pytest.fixture(scope="session")
def chromium_executable() -> str:
    """Locate the installed browser before per-test XDG cache isolation."""
    with sync_playwright() as driver:
        driver.request.new_context().dispose()
        return driver.chromium.executable_path


@pytest.fixture(params=["camoufox", "chromium"])
def oauth_page(
    request: pytest.FixtureRequest, tmp_path: Path, chromium_executable: str
) -> Iterator[Page]:
    """Exercise consent navigation in both Firefox and Chromium browser engines headlessly."""
    if request.param == "camoufox":
        with BrowserWorker() as worker:
            with worker.session(tmp_path / "oauth-browser", PacingPolicy("fast")) as browser:
                yield browser.owned_page()
    else:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=chromium_executable, headless=True)
            try:
                yield browser.new_page()
            finally:
                browser.close()


@pytest.mark.browser
def test_browser_oauth_form_submission(
    listener: HTTPServer, database: Database, oauth_page: Page, caplog: pytest.LogCaptureFixture
) -> None:
    """Submit the rendered consent form with browser origin/referrer/cookie rules and redeem its code."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.mcp.public_base_url = "https://audre.example"
    setup.settings.mcp.port = listener.port
    users = UserService(database, setup.paths.config_dir)
    password = " pasted-!@#$%^&*()_+-=[]{};:'\",.<>/?`~\\é用户 "
    users.add("alice", password)
    listener.start(MCPService(setup, database).application())
    caplog.set_level(logging.DEBUG, logger="audre.mcp.transport")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{listener.port}", headers={"Host": "audre.example"}
    ) as http:
        flow = OAuthFlow(http)
        ingress = OAuthBrowserIngress(http)
        page = oauth_page
        page.route("**/*", ingress.route)
        page.goto("https://audre.example/authorize?" + urlencode(flow.parameters()))
        page.get_by_label("Username", exact=True).fill("alice")
        page.get_by_label("Password", exact=True).fill(password)
        page.get_by_role("button", name="Sign in and allow read access").click()
        page.wait_for_url(
            "https://client.example/callback?**", wait_until="domcontentloaded", timeout=10000
        )
        callback = parse_qs(urlsplit(page.url).query)
        assert callback["state"] == ["fixture-state"]
        assert ingress.form_headers["origin"] == "https://audre.example"
        assert ingress.form_headers["referer"] == "https://audre.example/"
        assert flow.exchange(callback["code"][0]).status_code == 200
        page.goto("https://audre.example/authorize?" + urlencode(flow.parameters()))
        page.get_by_role("button", name="Deny access").click()
        page.wait_for_url(
            "https://client.example/callback?**", wait_until="domcontentloaded", timeout=10000
        )
        denied = parse_qs(urlsplit(page.url).query)
        assert denied["error"] == ["access_denied"]
        assert denied["state"] == ["fixture-state"]
        assert "MCP HTTP POST /authorize -> 302" in caplog.text
        assert "MCP HTTP POST /token -> 200" in caplog.text
        service_messages = "\n".join(
            record.getMessage() for record in caplog.records if record.name.startswith("audre.mcp")
        )
        for secret in (password, "fixture-state", callback["code"][0]):
            assert secret not in service_messages


class MCPFixtureData:
    """Publish two private entity hierarchies and mixed-scope diagnostics for HTTP checks."""

    def __init__(self, database: Database, config_dir: Path) -> None:
        self.children: dict[str, int] = {}
        now = datetime.now(UTC)
        for name in ("facebook_groups", "reddit_subreddits"):
            entity = EntityLoader(config_dir).load(name)
            items = [
                CollectedRecord(
                    entity=name,
                    source_identity='["fixture","post","root"]',
                    target="fixture",
                    retrieved_at=now,
                    schema_version=entity.schema_version,
                    payload={
                        "id": "root",
                        "node_type": "post",
                        "kind": "post",
                        "content": name + " root",
                    },
                ),
                CollectedRecord(
                    entity=name,
                    source_identity='["fixture","comment","child"]',
                    target="fixture",
                    source_parent_identity='["fixture","post","root"]',
                    retrieved_at=now,
                    schema_version=entity.schema_version,
                    payload={
                        "id": "child",
                        "node_type": "comment",
                        "kind": "comment",
                        "content": name + " child",
                    },
                ),
            ]
            result = Publisher(database).publish(
                items,
                {name: entity},
                PublicationContext(
                    run_id=RunId(value=uuid4()),
                    attempt_id=AttemptId(value=uuid4()),
                    profile="shared",
                    plan="fixture",
                ),
                now,
            )
            self.children[name] = result.record_ids[1]
        writer = EventWriter(database, SecretRedactor())
        lifecycle = AuditLifecycle(writer)
        run = lifecycle.start_run("shared", "fixture", 1, "fixture", "fixture", now)
        for name in ("facebook_groups", "reddit_subreddits"):
            attempt = lifecycle.start_attempt(run, name, [name], now)
            writer.append(
                DiagnosticEvent(
                    occurred_at=now,
                    severity="error" if name == "facebook_groups" else "warning",
                    operation="fixture",
                    message=name + " scoped event",
                    run_id=run.id,
                    attempt_id=attempt.id,
                    entities=[name],
                )
            )
        writer.append(
            DiagnosticEvent(
                occurred_at=now,
                severity="warning",
                operation="mixed",
                message="hidden-shared-message",
                entities=["facebook_groups", "reddit_subreddits"],
                details={"private": "hidden-shared-detail"},
                entity_details={
                    "facebook_groups": {"value": "facebook-private-detail"},
                    "reddit_subreddits": {"value": "reddit-visible-detail"},
                },
            )
        )
        writer.append(
            DiagnosticEvent(
                occurred_at=now,
                severity="error",
                operation="unscoped",
                message="hidden-unscoped-message",
            )
        )


@pytest.mark.parametrize("failure", ["wrong_password", "unknown_user", "inactive_user"])
def test_oauth_login_failure_warns_without_credentials(
    listener: HTTPServer, database: Database, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    """Report failed sign-ins privately while preserving the form and allowing a retry."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.mcp.public_base_url = "https://audre.example"
    setup.settings.mcp.port = listener.port
    users = UserService(database, setup.paths.config_dir)
    username = "private-reader@example.com"
    password = " exact-!@#$%^&*()_+-=[]{};:'\",.<>/?`~\\é用户 "
    user = users.add(username, password)
    if failure == "inactive_user":
        with database.transaction() as session:
            row = session.get(UserRow, str(user.id))
            assert row is not None
            row.active = False
    listener.start(MCPService(setup, database).application())
    with httpx.Client(
        base_url=f"http://127.0.0.1:{listener.port}", headers={"Host": "audre.example"}
    ) as http:
        flow = OAuthFlow(http)
        rejected = flow.submit(
            "unknown-reader@example.com" if failure == "unknown_user" else username,
            "wrong-private-password" if failure == "wrong_password" else password,
        )
        assert rejected.status_code == 200
        assert "Unable to sign in with those credentials." in rejected.text
        assert "location" not in rejected.headers
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.name == "audre.mcp.oauth" and record.levelno == logging.WARNING
        ]
        assert warnings == ["OAuth sign-in failed: invalid credentials or inactive account"]
        for secret in (username, password, "unknown-reader@example.com", "wrong-private-password"):
            assert secret not in caplog.text
            assert secret not in rejected.text
        with database.transaction() as session:
            row = session.get(UserRow, str(user.id))
            assert row is not None
            row.active = True
        assert flow.exchange(flow.authorize(username, password)).status_code == 200


@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post"])
@pytest.mark.parametrize("username", ["alice", "Alice+Alerts@Example.COM"])
def test_confidential_oauth_client(
    listener: HTTPServer, database: Database, method: str, username: str
) -> None:
    """Require each registered confidential-client authentication method in addition to PKCE."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.mcp.public_base_url = "https://audre.example"
    setup.settings.mcp.port = listener.port
    UserService(database, setup.paths.config_dir).add(username, "private-fixture-password")
    listener.start(MCPService(setup, database).application())
    with httpx.Client(
        base_url=f"http://127.0.0.1:{listener.port}",
        headers={"Host": "audre.example", "Accept": "application/json, text/event-stream"},
    ) as http:
        flow = OAuthFlow(http, method)
        code = flow.authorize(username.lower(), "private-fixture-password")
        assert flow.exchange(code).status_code in {400, 401}
        assert flow.client_secret
        if method == "client_secret_basic":
            credentials = base64.b64encode(
                f"{flow.client_id}:{flow.client_secret}".encode()
            ).decode()
            http.headers["Authorization"] = f"Basic {credentials}"
            token = flow.exchange(code)
        else:
            token = flow.exchange(code, client_secret=flow.client_secret)
        assert token.status_code == 200, token.text
        http.headers["Authorization"] = f'Bearer {token.json()["access_token"]}'
        client = MCPClient(http)
        client.initialize()
        schemas = client.call("schemas", {"entities": []})
        assert not schemas.get("isError") and "reddit_subreddits" not in str(schemas)


def test_real_oauth_consent_pkce_refresh_and_current_grants(
    listener: HTTPServer, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    """Issue real OAuth credentials and enforce fresh permissions through real MCP HTTP calls."""
    caplog.set_level(logging.DEBUG, logger="audre.mcp.transport")
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.mcp.port = listener.port
    setup.settings.mcp.public_base_url = "https://audre.example"
    users = UserService(database, setup.paths.config_dir)
    users.add("alice", "private-fixture-password")
    users.grant("alice", "reddit_subreddits")
    users.add("bob", "private-bob-password")
    users.grant("bob", "facebook_groups")
    data = MCPFixtureData(database, setup.paths.config_dir)
    service = MCPService(setup, database)
    listener.start(service.application())
    with httpx.Client(
        base_url=f"http://127.0.0.1:{listener.port}",
        headers={"Host": "audre.example", "Accept": "application/json, text/event-stream"},
    ) as http:
        metadata = http.get("/.well-known/oauth-authorization-server")
        assert metadata.status_code == 200, metadata.text
        assert metadata.json()["issuer"] == "https://audre.example"
        protected = http.get("/.well-known/oauth-protected-resource/mcp")
        assert protected.status_code == 200, protected.text
        assert protected.json()["authorization_servers"] == [metadata.json()["issuer"]]
        assert protected.json()["resource"] == "https://audre.example/mcp"
        unauthenticated = MCPClient(http).request("tools/list")
        assert unauthenticated.status_code == 401
        assert "MCP RPC method=unread HTTP=401 outcome=http_error" in caplog.text
        assert "resource_metadata" in unauthenticated.headers["www-authenticate"]
        flow = OAuthFlow(http)
        code = flow.authorize("alice", "private-fixture-password")
        assert flow.exchange(code, code_verifier="b" * 64).status_code == 400
        assert flow.exchange(code, resource="https://other.example/mcp").status_code == 400
        token = flow.exchange(code)
        assert token.status_code == 200, token.text
        assert flow.exchange(code).status_code == 400
        issued = token.json()
        http.headers["Authorization"] = f'Bearer {issued["access_token"]}'
        client = MCPClient(http)
        client.initialize()
        schemas = client.call("schemas", {"entities": []})
        assert "reddit_subreddits" in str(schemas) and "facebook_groups" not in str(schemas)
        denied_schema = client.call("schemas", {"entities": ["facebook_groups"]})
        assert denied_schema.get("isError") and "Entity access denied" in str(denied_schema)
        inventory = client.call("entities", {"query": {"include_summary": True}})[
            "structuredContent"
        ]
        assert {item["entity"] for item in inventory["entities"]} == {"reddit_subreddits"}
        metrics = client.call("analytics", {"query": {"entity": "reddit_subreddits"}})[
            "structuredContent"
        ]
        assert metrics["records"] == 2 and "facebook_groups" not in str(metrics)
        assert metrics["posts"] == 1 and metrics["comments"] == 1
        assert metrics["discussion"]["mean"] == 1
        all_records = client.call("records", {"query": {"profile": "shared"}})["structuredContent"]
        assert all_records["total_matches"] == 2
        assert "facebook_groups" not in str(all_records)
        targets = client.call("targets", {"query": {"entity": "reddit_subreddits"}})[
            "structuredContent"
        ]["targets"]
        assert len(targets) == 1
        selection = {"entity": "reddit_subreddits", "target": targets[0]["target"]}
        assert all_records["target_metadata"] == targets
        assert not client.call("target_history", {"query": selection}).get("isError")
        for name, arguments in (
            ("entities", {"entity": "facebook_groups"}),
            ("analytics", {"entity": "facebook_groups"}),
            ("targets", {"entity": "facebook_groups"}),
            ("target_history", selection | {"entity": "facebook_groups"}),
            ("records", {"targets": [selection | {"entity": "facebook_groups"}]}),
            ("events", {"targets": [selection | {"entity": "facebook_groups"}]}),
            ("status", {"targets": [selection | {"entity": "facebook_groups"}]}),
        ):
            denied = client.call(name, {"query": arguments})
            assert denied.get("isError") and "Entity access denied" in str(denied)
        context = client.call(
            "records",
            {
                "query": {
                    "record_ids": [data.children["reddit_subreddits"]],
                    "mode": "new_in_context",
                }
            },
        )["structuredContent"]
        assert context["total_matches"] == 1 and len(context["records"]) == 2
        hidden = client.call(
            "records",
            {"query": {"record_ids": [data.children["facebook_groups"]], "mode": "new_in_context"}},
        )["structuredContent"]
        assert hidden["total_matches"] == 0 and hidden["records"] == [] and hidden["schemas"] == []
        events = str(client.call("events", {"query": {}}))
        assert "reddit-visible-detail" in events
        assert all(
            value not in events
            for value in (
                "facebook-private-detail",
                "hidden-unscoped-message",
                "hidden-shared-message",
                "hidden-shared-detail",
            )
        )
        summaries = client.call("status", {"query": {}})["structuredContent"]["runs"]
        assert len(summaries) == 1
        assert summaries[0]["attempt_count"] == 1
        assert summaries[0]["warning_count"] == 1 and summaries[0]["error_count"] == 0
        bob_flow = OAuthFlow(http)
        bob_token = bob_flow.exchange(bob_flow.authorize("bob", "private-bob-password")).json()
        http.headers["Authorization"] = f'Bearer {bob_token["access_token"]}'
        assert "facebook_groups" in str(client.call("schemas", {"entities": []}))
        assert client.call("records", {"query": {"entities": ["reddit_subreddits"]}}).get("isError")
        users.delete("bob")
        assert client.request("tools/list").status_code == 401
        http.headers["Authorization"] = f'Bearer {issued["access_token"]}'
        users.revoke("alice", "reddit_subreddits")
        assert "reddit_subreddits" not in str(client.call("schemas", {"entities": []}))
        assert client.call("targets", {"query": {"entity": "reddit_subreddits"}}).get("isError")
        assert client.call("target_history", {"query": selection}).get("isError")
        assert client.call("status", {"query": {}})["structuredContent"]["runs"] == []
        assert client.call("entities", {"query": {}})["structuredContent"]["entities"] == []
        assert client.call("analytics", {"query": selection}).get("isError")
        with database.transaction() as session:
            persisted = session.get(OAuthTokenRow, OAuthStore.digest(issued["access_token"]))
            assert persisted is not None
            persisted.resource = "https://other.example/mcp"
        assert client.request("tools/list").status_code == 401
        with database.transaction() as session:
            persisted = session.get(OAuthTokenRow, OAuthStore.digest(issued["access_token"]))
            assert persisted is not None
            persisted.resource = "https://audre.example/mcp"
            persisted.issuer = "https://other.example"
        assert client.request("tools/list").status_code == 401
        with database.transaction() as session:
            persisted = session.get(OAuthTokenRow, OAuthStore.digest(issued["access_token"]))
            assert persisted is not None
            persisted.issuer = "https://audre.example"
            persisted.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        assert client.request("tools/list").status_code == 401
        refreshed = http.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "client_id": flow.client_id,
                "refresh_token": issued["refresh_token"],
                "resource": "https://audre.example/mcp",
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        assert client.request("tools/list").status_code == 401
        http.headers["Authorization"] = f'Bearer {refreshed.json()["access_token"]}'
        assert client.request("tools/list").status_code == 200
        users.change_password("alice", "new-private-fixture-password")
        assert client.request("tools/list").status_code == 401


def test_oauth_restart_and_refresh_replay(listener: HTTPServer, database: Database) -> None:
    """Retain clients, unused codes, tokens, and signing material across HTTP service restart."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.mcp.public_base_url = "https://audre.example"
    users = UserService(database, setup.paths.config_dir)
    users.add("alice", "private-fixture-password")
    setup.settings.mcp.port = listener.port
    listener.start(MCPService(setup, database).application())
    headers = {"Host": "audre.example", "Accept": "application/json, text/event-stream"}
    with httpx.Client(base_url=f"http://127.0.0.1:{listener.port}", headers=headers) as http:
        flow = OAuthFlow(http)
        first = flow.exchange(flow.authorize("alice", "private-fixture-password")).json()
        pending_code = flow.authorize("alice", "private-fixture-password")
    with database.read() as session:
        secret = session.get(ServiceSecretRow, "oauth.session")
        assert secret is not None
        original_secret = secret.value
    listener.close()
    restarted = HTTPServer()
    fresh_database = Database(database.engine.url)
    try:
        setup.settings.mcp.port = restarted.port
        restarted.start(MCPService(setup, fresh_database).application())
        with fresh_database.read() as session:
            secret = session.get(ServiceSecretRow, "oauth.session")
            assert secret is not None and secret.value == original_secret
        with httpx.Client(base_url=f"http://127.0.0.1:{restarted.port}", headers=headers) as http:
            flow.http = http
            http.headers["Authorization"] = f'Bearer {first["access_token"]}'
            client = MCPClient(http)
            client.initialize()
            assert client.request("tools/list").status_code == 200
            assert flow.exchange(pending_code).status_code == 200
            refresh = {
                "grant_type": "refresh_token",
                "client_id": flow.client_id,
                "refresh_token": first["refresh_token"],
                "resource": "https://audre.example/mcp",
            }
            renewed = http.post("/token", data=refresh)
            assert renewed.status_code == 200, renewed.text
            http.headers["Authorization"] = f'Bearer {renewed.json()["access_token"]}'
            assert client.request("tools/list").status_code == 200
            assert http.post("/token", data=refresh).status_code == 400
            assert client.request("tools/list").status_code == 401
    finally:
        restarted.close()
        fresh_database.close()


def test_oauth_rejects_invalid_consent_and_expired_credentials(
    listener: HTTPServer, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    """Reject invalid redirects, absent PKCE, forged consent, and expired credentials over HTTP."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.mcp.public_base_url = "https://audre.example"
    setup.settings.mcp.port = listener.port
    users = UserService(database, setup.paths.config_dir)
    users.add("alice", "private-fixture-password")
    listener.start(MCPService(setup, database).application())
    with httpx.Client(
        base_url=f"http://127.0.0.1:{listener.port}",
        headers={"Host": "audre.example", "Accept": "application/json, text/event-stream"},
    ) as http:
        flow = OAuthFlow(http)
        unknown_client = http.get(
            "/authorize",
            params=flow.parameters()
            | {"client_id": "alice", "state": "private-authorization-state"},
        )
        assert unknown_client.status_code == 400
        assert unknown_client.json()["error"] == "invalid_client"
        assert (
            "AUDRE login username is not an OAuth client ID"
            in unknown_client.json()["error_description"]
        )
        assert "OAuth authorization rejected (invalid_client)" in caplog.text
        assert "private-authorization-state" not in caplog.text
        assert "location" not in unknown_client.headers
        for overrides in (
            {"code_challenge": ""},
            {"code_challenge_method": "plain"},
            {"redirect_uri": "https://attacker.example/callback"},
            {"resource": "https://other.example/mcp"},
            {"scope": "admin"},
        ):
            rejected = http.get("/authorize", params=flow.parameters() | overrides)
            assert rejected.status_code == 400
            assert "attacker.example" not in rejected.headers["content-security-policy"]
        invalid_registration = http.post(
            "/register",
            json={
                "redirect_uris": ["http://attacker.example/callback"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert invalid_registration.status_code == 400
        page = http.get("/authorize", params=flow.parameters())
        cookie = page.headers["set-cookie"].split(";", 1)[0]
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)
        assert csrf is not None
        assert (
            http.post(
                "/authorize",
                params=flow.parameters(),
                headers={"Cookie": cookie},
                data={
                    "csrf": "forged",
                    "decision": "allow",
                    "username": "alice",
                    "password": "private-fixture-password",
                },
            ).status_code
            == 400
        )
        denied = http.post(
            "/authorize",
            params=flow.parameters(),
            headers={"Cookie": cookie},
            data={"csrf": csrf[1], "decision": "deny"},
        )
        assert denied.status_code == 302 and "error=access_denied" in denied.headers["location"]
        code = flow.authorize("alice", "private-fixture-password")
        with database.transaction() as session:
            stored = session.get(OAuthCodeRow, OAuthStore.digest(code))
            assert stored is not None
            stored.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        assert flow.exchange(code).status_code == 400
        token = flow.exchange(flow.authorize("alice", "private-fixture-password")).json()
        with database.transaction() as session:
            stored_token = session.get(OAuthTokenRow, OAuthStore.digest(token["access_token"]))
            assert stored_token is not None
            stored_token.refresh_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            account = session.scalar(select(UserRow).where(UserRow.username == "alice"))
            assert account is not None
            account.active = False
        assert (
            http.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": flow.client_id,
                    "refresh_token": token["refresh_token"],
                    "resource": "https://audre.example/mcp",
                },
            ).status_code
            == 400
        )
        http.headers["Authorization"] = f'Bearer {token["access_token"]}'
        assert MCPClient(http).request("tools/list").status_code == 401


@pytest.mark.parametrize("no_auth", [True, False])
@pytest.mark.parametrize("debug", [False, True])
def test_real_mcp_cli_process(
    listener: HTTPServer, tmp_path: Path, no_auth: bool, debug: bool
) -> None:
    """Start each CLI serving mode and prove grants work before the first collection."""
    config_dir = tmp_path / "custom-config"
    initialized = subprocess.run(
        [
            sys.executable,
            "-m",
            "audre",
            "init",
            "--config-dir",
            str(config_dir),
            "--data-dir",
            str(tmp_path / "custom-data"),
            "--state-dir",
            str(tmp_path / "custom-state"),
            "--cache-dir",
            str(tmp_path / "custom-cache"),
            "--non-interactive",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert initialized.returncode == 0, initialized.stderr
    setup = PathResolver().resolve(DirectoryOverrides(config_dir=config_dir))
    config = setup.paths.config_dir / "audre.toml"
    configuration = config.read_text().replace("port = 8000", f"port = {listener.port}")
    if not no_auth:
        configuration = configuration.replace(
            "[mcp]", '[mcp]\npublic_base_url = "https://audre.example"'
        )
    config.write_text(configuration)
    if not no_auth:
        for arguments, private_input in (
            (["users", "add", "alice", "--password-stdin"], "private-fixture-password\n"),
            (["users", "grant", "alice", "reddit_subreddits"], None),
        ):
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "audre",
                    *arguments,
                    "--non-interactive",
                    "--config-dir",
                    str(setup.paths.config_dir),
                ],
                input=private_input,
                text=True,
                capture_output=True,
                check=False,
            )
            assert result.returncode == 0, result.stderr
    alternate_env = tmp_path / "alternate.env"
    alternate_env.write_text('OPENAI_API_KEY="private-fixture-key"\n')
    (config_dir / ".env").write_bytes(b"\xff")
    listener.close()
    output = tmp_path / "mcp-startup.txt"
    with output.open("w") as stream:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "audre",
                "mcp",
                "serve",
                *(["--no-auth"] if no_auth else []),
                *(["--debug"] if debug else []),
                "--non-interactive",
                "--config-dir",
                str(setup.paths.config_dir),
                "--env-file",
                str(alternate_env),
            ],
            stdout=stream,
            stderr=stream,
        )
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{listener.port}",
                timeout=1,
                headers={
                    "Accept": "application/json, text/event-stream",
                    **({} if no_auth else {"Host": "audre.example"}),
                },
            ) as http:
                deadline = monotonic() + 15
                while True:
                    assert process.poll() is None, output.read_text()
                    try:
                        ready = http.get("/")
                        if ready.status_code != 503:
                            break
                    except httpx.ConnectError:
                        pass
                    assert monotonic() < deadline, output.read_text()
                    Event().wait(0.05)
                client = MCPClient(http)
                if not no_auth:
                    flow = OAuthFlow(http)
                    rejected = flow.submit("alice", "wrong-private-password")
                    assert "Unable to sign in with those credentials." in rejected.text
                    assert "WARNING audre.mcp.oauth: OAuth sign-in failed" in output.read_text()
                    assert "wrong-private-password" not in output.read_text()
                    token = flow.exchange(
                        flow.authorize("alice", "private-fixture-password")
                    ).json()
                    http.headers["Authorization"] = f'Bearer {token["access_token"]}'
                client.initialize()
                assert (
                    client.call("records", {"query": {}})["structuredContent"]["total_matches"] == 0
                )
                schemas = str(client.call("schemas", {"entities": []}))
                assert "reddit_subreddits" in schemas
                if no_auth:
                    assert "authentication disabled" in output.read_text()
                    assert f"http://127.0.0.1:{listener.port}/mcp" in output.read_text()
                    assert "facebook_groups" in schemas
                else:
                    assert "OAuth required" in output.read_text()
                    assert "https://audre.example/mcp" in output.read_text()
                    assert "facebook_groups" not in schemas
                assert "private-fixture-key" not in output.read_text()
                assert (
                    "DEBUG audre.mcp.transport: MCP HTTP POST /mcp -> 200" in output.read_text()
                ) == debug
        finally:
            process.terminate()
            process.wait(timeout=10)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.2", "localhost"])
def test_no_auth_requires_loopback_ip(host: str) -> None:
    """Reject external listeners and ambiguous hostname resolution for unprotected data."""
    with pytest.raises(ConfigurationError, match="loopback"):
        ServiceAddress.resolve(MCPSettings(listen_address=host), no_auth=True)


def test_service_origins() -> None:
    """Require OAuth configuration by default and construct explicit local IPv6 URLs."""
    with pytest.raises(ConfigurationError, match="HTTPS"):
        ServiceAddress.resolve(MCPSettings())
    for origin in (
        "http://audre.example",
        "https://audre.example/path",
        "https://u:p@audre.example",
    ):
        with pytest.raises(ConfigurationError):
            ServiceAddress.resolve(MCPSettings(public_base_url=origin))
    assert ServiceAddress.resolve(MCPSettings(listen_address="::1"), no_auth=True).resource == (
        "http://[::1]:8000/mcp"
    )
    remote = ServiceAddress.resolve(MCPSettings(public_base_url="https://audre.example/"))
    assert remote.resource == "https://audre.example/mcp" and not remote.no_auth
    canonical = ServiceAddress.resolve(MCPSettings(public_base_url="https://AUDRE.example:443/"))
    assert canonical.origin == remote.origin


@pytest.mark.parametrize("no_auth", [True, False], ids=["local", "oauth"])
def test_initialize_advertises_png_logo(
    listener: HTTPServer, database: Database, no_auth: bool
) -> None:
    """Advertise the packaged PNG in serverInfo over real local and authenticated MCP HTTP."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.mcp.port = listener.port
    headers = {"Accept": "application/json, text/event-stream"}
    if not no_auth:
        setup.settings.mcp.public_base_url = "https://audre.example"
        headers["Host"] = "audre.example"
        UserService(database, setup.paths.config_dir).add("alice", "private-fixture-password")
    listener.start(MCPService(setup, database, no_auth=no_auth).application())
    with httpx.Client(base_url=f"http://127.0.0.1:{listener.port}", headers=headers) as http:
        if not no_auth:
            flow = OAuthFlow(http)
            token = flow.exchange(flow.authorize("alice", "private-fixture-password"))
            assert token.status_code == 200, token.text
            http.headers["Authorization"] = f'Bearer {token.json()["access_token"]}'
        initialized = MCPClient(http).initialize()
        server_info = initialized["serverInfo"]
        assert server_info["name"] == "AUDRE"
        assert len(server_info["icons"]) == 1
        icon = server_info["icons"][0]
        assert icon["mimeType"] == "image/png"
        assert icon["sizes"] == ["512x512"]
        prefix, encoded = icon["src"].split(",", 1)
        assert prefix == "data:image/png;base64"
        image = base64.b64decode(encoded, validate=True)
        assert image == files("audre").joinpath("assets/brand/logo.png").read_bytes()
        assert image[:8] == b"\x89PNG\r\n\x1a\n"
        assert int.from_bytes(image[16:20], "big") == 512
        assert int.from_bytes(image[20:24], "big") == 512


def test_real_local_mcp_reads_and_rejects_mutations(
    listener: HTTPServer, database: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Read schemas/data/diagnostics without accounts while enforcing the local HTTP boundary."""
    del tmp_path
    caplog.set_level(logging.DEBUG, logger="audre.mcp.transport")
    Initializer().initialize()
    setup = PathResolver().resolve()
    setup.settings.mcp.port = listener.port
    address = ServiceAddress.resolve(setup.settings.mcp, no_auth=True)
    tools = ObservationTools(setup, database, no_auth=True)
    transport = ObservationTransport(address, tools)
    listener.start(transport.application())
    now = datetime.now(UTC)
    EventWriter(database, SecretRedactor()).append(
        DiagnosticEvent(
            occurred_at=now, severity="warning", operation="local", message="Unscoped fixture"
        )
    )
    with httpx.Client(
        base_url=address.origin, headers={"Accept": "application/json, text/event-stream"}
    ) as http:
        client = MCPClient(http)
        client.initialize()
        listing = client.request("tools/list").json()["result"]["tools"]
        assert "MCP RPC method=initialize HTTP=200 outcome=result" in caplog.text
        assert "MCP RPC method=tools/list HTTP=200 outcome=result tools=9" in caplog.text
        assert {tool["name"] for tool in listing} == {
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
        assert all(tool["annotations"]["readOnlyHint"] for tool in listing)
        schemas = client.call("schemas", {"entities": []})
        assert not schemas.get("isError"), schemas
        assert 'tool="schemas" arguments={"entities": []}' in caplog.text
        assert "facebook_groups" in str(schemas) and "reddit_subreddits" in str(schemas)
        empty = client.call("records", {"query": {}})
        assert empty["structuredContent"]["total_matches"] == 0
        assert 'tool="records" arguments={"query": {}}' in caplog.text
        entity = EntityLoader(setup.paths.config_dir).load("reddit_subreddits")
        publication = Publisher(database).publish(
            [
                CollectedRecord(
                    entity=entity.name,
                    source_identity='["fixture","post","root"]',
                    target="fixture",
                    retrieved_at=now,
                    schema_version=entity.schema_version,
                    payload={
                        "id": "root",
                        "node_type": "post",
                        "kind": "post",
                        "content": "Observed fixture",
                    },
                )
            ],
            {entity.name: entity},
            PublicationContext(
                run_id=RunId(value=uuid4()),
                attempt_id=AttemptId(value=uuid4()),
                profile="fixture",
                plan="fixture",
            ),
            now,
        )
        found = client.call("records", {"query": {"record_ids": publication.record_ids}})
        assert found["structuredContent"]["total_matches"] == 1
        assert "Observed fixture" in str(found)
        assert "Unscoped fixture" in str(client.call("events", {"query": {}}))
        assert not client.call("status", {"query": {}}).get("isError")
        denied = client.call("run", {"profile": "default"})
        assert denied.get("isError")
        assert http.get("/.well-known/oauth-authorization-server").status_code == 404
        assert http.post("/mcp", headers={"Host": "attacker.example"}, json={}).status_code == 403
        assert (
            http.post("/mcp", headers={"Origin": "https://attacker.example"}, json={}).status_code
            == 403
        )
        assert http.post("/mcp", headers={"Origin": "null"}, json={}).status_code == 403
        assert "host_matches=False" in caplog.text
        assert "origin=untrusted" in caplog.text
        assert "origin=null" in caplog.text
    with database.read() as session:
        for row in (UserRow, OAuthClientRow, ServiceSecretRow, RunRow):
            assert session.scalar(select(func.count()).select_from(row)) == 0
