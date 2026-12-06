"""Verify authorized existing-evidence reads, bounded content and no read-side mutations."""

from __future__ import annotations

from audre.domain.contracts import ProfileRun

import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select

from audre.config.initialize import Initializer
from audre.config.paths import PathResolver
from audre.config.settings import DiagnosticsSettings
from audre.diagnostics.artifacts import ArtifactStore
from audre.diagnostics.evidence import EvidenceObservations
from audre.diagnostics.events import AuditLifecycle, EventWriter
from audre.diagnostics.redaction import SecretRedactor
from audre.domain.contracts import Event
from audre.domain.evidence_queries import EvidenceQuery
from audre.mcp.service import MCPService
from audre.storage.database import Database
from audre.storage.tables import ArtifactRow
from audre.users.service import UserService
from .test_mcp_transport import HTTPServer, MCPClient, OAuthFlow


class EvidenceFixture:
    """Attach actual managed artifacts to explicit event and attempt ownership."""

    def __init__(self, database: Database, state_dir: Path) -> None:
        self.database: Database = database
        self.writer: EventWriter = EventWriter(database, SecretRedactor())
        self.lifecycle: AuditLifecycle = AuditLifecycle(self.writer)
        self.now: datetime = datetime.now(UTC)
        self.run: ProfileRun = self.lifecycle.start_run(
            "default", "test", 1, "test", "owner", self.now
        )
        self.store: ArtifactStore = ArtifactStore(
            state_dir,
            database,
            DiagnosticsSettings(snapshots=True, traces=True, screenshots=True),
            SecretRedactor(),
        )

    def add(
        self,
        *,
        entities: list[str] | None = None,
        attempt_entities: list[str] | None = None,
        content: str = "Observed text password=private",
    ) -> UUID:
        """Store one text capture and return the ID advertised by its event."""
        entities = entities or ["reddit_subreddits"]
        attempt = self.lifecycle.start_attempt(
            self.run, "collect", attempt_entities or entities, self.now
        )
        artifact = self.store.write_text("snapshot", content, self.now, run_id=self.run.id)
        self.writer.emit(
            Event(
                occurred_at=self.now,
                severity="info",
                operation="browser.evidence",
                message="capture",
                entities=entities,
                run_id=self.run.id,
                attempt_id=attempt.id,
                artifacts=[artifact],
            )
        )
        return artifact.id


def test_evidence_availability_bounds_ownership_and_read_only(
    database: Database, tmp_path: Path
) -> None:
    """Every outcome preserves rows/files and refuses hidden ownership or non-managed paths."""
    fixture = EvidenceFixture(database, tmp_path)
    ids = {
        name: fixture.add(content="x" * 2000 if name == "large" else "password=private captured")
        for name in (
            "good",
            "expired",
            "missing",
            "active",
            "unsupported",
            "large",
            "escape",
            "symlink",
        )
    }
    mixed = fixture.add(attempt_entities=["reddit_subreddits", "facebook_groups"])
    hidden = fixture.add(entities=["facebook_groups"])
    with database.transaction() as session:
        for name, identifier in ids.items():
            row = session.get(ArtifactRow, str(identifier))
            assert row is not None
            if name == "expired":
                row.expires_at = fixture.now - timedelta(seconds=1)
                row.availability = "expired"
            elif name == "good":
                row.expires_at = fixture.now - timedelta(days=30)
            elif name == "missing":
                fixture.store.path(row.relative_path).unlink()
            elif name == "active":
                row.active = True
            elif name == "unsupported":
                row.kind = "export"
            elif name == "escape":
                row.relative_path = "../private.txt"
            elif name == "symlink":
                path = fixture.store.path(row.relative_path)
                path.unlink()
                path.symlink_to(tmp_path / "private.txt")
    (tmp_path / "private.txt").write_text("private browser credentials")
    reader_locks = Path(f"{database.engine.url.database}-shm")
    before_files = {
        str(path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file() and path != reader_locks
    }
    with database.read() as session:
        before_rows = [
            dict(row) for row in session.execute(select(ArtifactRow.__table__)).mappings()
        ]
    reader = EvidenceObservations(database, tmp_path)
    allowed = frozenset({"reddit_subreddits"})
    good = reader.query(EvidenceQuery(artifact_id=ids["good"]), allowed_entities=allowed)
    assert good.availability == "available" and good.encoding == "utf-8"
    assert "private" not in str(good.content) and "[REDACTED]" in str(good.content)
    for name, expected in (
        ("expired", "expired"),
        ("missing", "unavailable"),
        ("active", "active"),
        ("unsupported", "unsupported"),
        ("large", "too_large"),
        ("escape", "unavailable"),
        ("symlink", "unavailable"),
    ):
        assert (
            reader.query(
                EvidenceQuery(artifact_id=ids[name], max_response_bytes=1024),
                allowed_entities=allowed,
            ).availability
            == expected
        )
    for identifier in (mixed, hidden, uuid4()):
        result = reader.query(EvidenceQuery(artifact_id=identifier), allowed_entities=allowed)
        assert (
            result.availability == "unavailable" and result.content is None and result.kind is None
        )
    assert before_files == {
        str(path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file() and path != reader_locks
    }
    with database.read() as session:
        assert before_rows == [
            dict(row) for row in session.execute(select(ArtifactRow.__table__)).mappings()
        ]


def test_real_authenticated_mcp_event_evidence_and_revocation(database: Database) -> None:
    """A real OAuth client follows event artifact IDs and loses access immediately on revocation."""
    Initializer().initialize()
    setup = PathResolver().resolve()
    fixture = EvidenceFixture(database, setup.paths.state_dir)
    good = fixture.add()
    mixed = fixture.add(attempt_entities=["reddit_subreddits", "facebook_groups"])
    expired = fixture.add()
    large = fixture.add(content="x" * 2000)
    with database.transaction() as session:
        row = session.get(ArtifactRow, str(expired))
        assert row is not None
        row.availability = "expired"
    users = UserService(database, setup.paths.config_dir)
    users.add("alice", "fixture-password")
    users.grant("alice", "reddit_subreddits")
    server = HTTPServer()
    setup.settings.mcp.port = server.port
    setup.settings.mcp.public_base_url = "https://audre.example"
    server.start(MCPService(setup, database).application())
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.port}",
            headers={"Host": "audre.example", "Accept": "application/json, text/event-stream"},
        ) as http:
            flow = OAuthFlow(http)
            token = flow.exchange(flow.authorize("alice", "fixture-password")).json()[
                "access_token"
            ]
            http.headers["Authorization"] = f"Bearer {token}"
            client = MCPClient(http)
            client.initialize()
            events = client.call(
                "events", {"query": {"operations": ["browser.evidence"], "tail": "all"}}
            )["structuredContent"]
            identifiers = {
                artifact["id"] for event in events["events"] for artifact in event["artifacts"]
            }
            assert str(good) in identifiers
            for identifier, expected in (
                (good, "available"),
                (mixed, "unavailable"),
                (expired, "expired"),
                (large, "too_large"),
                (uuid4(), "unavailable"),
            ):
                result = client.call(
                    "evidence",
                    {"query": {"artifact_id": str(identifier), "max_response_bytes": 1024}},
                )["structuredContent"]
                assert result["availability"] == expected
            assert client.call(
                "evidence", {"query": {"artifact_id": str(good), "path": "/etc/passwd"}}
            )["isError"]
            users.revoke("alice", "reddit_subreddits")
            result = client.call("evidence", {"query": {"artifact_id": str(good)}})[
                "structuredContent"
            ]
            assert result["availability"] == "unavailable" and result["content"] is None
    finally:
        server.close()


def test_masked_png_and_invalid_image_evidence(database: Database, tmp_path: Path) -> None:
    """Existing PNG evidence is encoded within the response bound; invalid files are unavailable."""
    fixture = EvidenceFixture(database, tmp_path)
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aH1sAAAAASUVORK5CYII="
    )
    reference = fixture.store.write_screenshot(png, fixture.now, run_id=fixture.run.id)
    fixture.writer.emit(
        Event(
            occurred_at=fixture.now,
            severity="info",
            operation="browser.evidence",
            message="image",
            run_id=fixture.run.id,
            entities=["reddit_subreddits"],
            artifacts=[reference],
        )
    )
    reader = EvidenceObservations(database, tmp_path)
    query = EvidenceQuery(artifact_id=reference.id)
    result = reader.query(query, allowed_entities=frozenset({"reddit_subreddits"}))
    assert result.availability == "available" and result.encoding == "base64"
    assert result.mime_type == "image/png" and result.size_bytes == len(png)
    assert base64.b64decode(result.content or "") == png
    (fixture.store.root / f"{reference.id}.png").write_bytes(b"not a PNG")
    assert reader.query(query).availability == "unavailable"
