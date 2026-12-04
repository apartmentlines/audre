"""Verify optional search configuration, durable intent and asynchronous recovery boundaries."""

from __future__ import annotations

import json
from pathlib import Path
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
from meilisearch import Client
from meilisearch.errors import MeilisearchApiError, MeilisearchCommunicationError
from requests import Response
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from audre.config.credentials import CredentialResolver, Credentials
from audre.config.paths import PathResolver
from audre.config.settings import ApplicationSettings, MeilisearchSettings
from audre.diagnostics.redaction import SecretRedactor
from audre.diagnostics.runtime import RuntimeMetadata
from audre.domain.errors import AudreError
from audre.search.backend import SearchBackend, SearchUnavailable
from audre.search.contracts import SearchQuery
from audre.search.projection import SearchProjection
from audre.search.reader import SearchReader
from audre.search.writer import SearchWriter
from audre.storage.data import DataService
from audre.storage.database import Database
from audre.storage.tables import RecordRow, SearchIndexRow, SearchRecordRow
from audre.storage.locks import Ownership, OwnershipUnavailable
from .test_publication import PublicationFixture


class SearchFixture:
    """Model explicit SDK task outcomes while using real migrations and publication transactions."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database
        self.publication: PublicationFixture = PublicationFixture(database)
        self.client: Mock = Mock(spec=Client)
        self.index: Mock = self.client.index.return_value
        self.index.get_settings.return_value = SearchProjection.SETTINGS
        self.client.get_tasks.return_value = SimpleNamespace(results=[])
        self.documents: dict[str, dict[str, object]] = {}
        self.status: str = "succeeded"
        self.payload_limit: int | None = None
        self.task_id: int = 0
        self.stamp: datetime = datetime.now(UTC)
        self.index.get_documents.side_effect = self.remote
        self.index.add_documents_json.side_effect = self.add
        self.index.delete_documents.side_effect = self.delete
        self.index.delete_all_documents.side_effect = self.clear

        def task_status(uid: int) -> SimpleNamespace:
            """Return the configured remote task status and submission timestamp."""
            del uid
            return SimpleNamespace(status=self.status, enqueued_at=self.stamp)

        self.client.get_task.side_effect = task_status
        self.backend: SearchBackend = SearchBackend(
            MeilisearchSettings(enabled=True), Credentials({}), client=cast(Client, self.client)
        )
        self.writer: SearchWriter = SearchWriter(database, self.backend)

    def remote(self, parameters: dict[str, object]) -> SimpleNamespace:
        """Return a paginated view like the official SDK's document iterator."""
        offset, limit = int(str(parameters["offset"])), int(str(parameters["limit"]))
        values = list(self.documents.values())
        return SimpleNamespace(results=values[offset : offset + limit], total=len(values))

    def task(self) -> SimpleNamespace:
        """Issue a distinct task identifier for each remote mutation."""
        self.task_id += 1
        return SimpleNamespace(task_uid=self.task_id, enqueued_at=self.stamp)

    def add(self, payload: bytes, primary_key: str) -> SimpleNamespace:
        """Commit only successful fake tasks and retain actual submitted bytes for assertions."""
        assert primary_key == "id"
        if self.payload_limit is not None and len(payload) > self.payload_limit:
            response = cast(
                Response,
                Mock(
                    spec=Response,
                    status_code=413,
                    text=b'{"code":"payload_too_large","message":"Payload too large"}'.decode(),
                ),
            )
            raise MeilisearchApiError("Payload too large", response)
        if self.status == "succeeded":
            self.documents.update({item["id"]: item for item in json.loads(payload)})
        return self.task()

    def delete(self, ids: list[str]) -> SimpleNamespace:
        """Apply remote deletion only on successful processing."""
        if self.status == "succeeded":
            for identifier in ids:
                self.documents.pop(identifier, None)
        return self.task()

    def clear(self) -> SimpleNamespace:
        """Model a failed clear retaining the remote document set."""
        if self.status == "succeeded":
            self.documents.clear()
        return self.task()


def test_search_credentials_defaults_and_redaction(tmp_path: Path) -> None:
    """Resolve dotenv/environment precedence while excluding TOML secrets from snapshots."""
    settings = MeilisearchSettings(
        http_address="localhost:7700", master_key=SecretStr("toml-secret")
    )
    assert settings.http_address == "http://localhost:7700"
    assert "toml-secret" not in repr(settings)
    assert "master_key" not in settings.model_dump()
    assert not ApplicationSettings().meilisearch.enabled
    (tmp_path / ".env").write_text("MEILI_MASTER_KEY=file-secret\n")
    credentials = CredentialResolver().resolve(
        tmp_path, environment={"MEILI_MASTER_KEY": "env-secret"}
    )
    assert credentials.get("MEILI_MASTER_KEY") == "env-secret"
    assert "env-secret" in credentials.redaction_values()
    backend = SearchBackend(settings, credentials)
    assert backend.client.config.api_key == "env-secret"
    assert SearchBackend(settings, Credentials({})).client.config.api_key == "toml-secret"
    assert (
        SearchBackend(settings, Credentials({"MEILI_MASTER_KEY": ""})).client.config.api_key is None
    )
    setup = PathResolver().resolve()
    setup.settings.meilisearch = settings
    assert "toml-secret" not in json.dumps(RuntimeMetadata.snapshot(setup))
    assert SecretRedactor().data({"MEILI_MASTER_KEY": "secret"}) == {
        "MEILI_MASTER_KEY": "[REDACTED]"
    }
    assert "secret" not in SecretRedactor().text("master_key=secret")


@pytest.mark.parametrize(
    "address",
    ["ftp://host", "http://user:secret@host", "http://host/path", "http://host?key=secret"],
)
def test_search_rejects_unsafe_addresses(address: str) -> None:
    """Do not allow secrets or unsupported transports in the visible server setting."""
    with pytest.raises(ValidationError):
        MeilisearchSettings(http_address=address)


def test_disabled_and_unavailable_recovery(caplog: pytest.LogCaptureFixture) -> None:
    """Disabled means zero requests; failures are sanitized and recover after bounded cooldown."""
    client = Mock(spec=Client)
    clock = [1.0]
    backend = SearchBackend(
        MeilisearchSettings(), Credentials({}), client=cast(Client, client), clock=lambda: clock[0]
    )
    assert not backend.available()
    client.get_version.assert_not_called()
    backend.enabled = True
    client.get_version.side_effect = MeilisearchCommunicationError("transport-secret")
    assert not backend.available()
    assert not backend.available()
    assert client.get_version.call_count == 1
    assert "transport-secret" not in caplog.text
    assert len(caplog.records) == 1
    clock[0] += 5
    backend.fail()
    assert backend.retry_at == 11
    clock[0] += 6
    client.get_version.side_effect = None
    assert backend.available()


def test_invalid_credentials_are_optional_and_sanitized(caplog: pytest.LogCaptureFixture) -> None:
    """An HTTP authentication failure disables the operation without leaking the server error."""
    client = Mock(spec=Client)
    response = cast(
        Response,
        Mock(
            spec=Response,
            status_code=401,
            text=b'{"code":"invalid_api_key","message":"private-token"}'.decode(),
        ),
    )
    client.get_version.side_effect = MeilisearchApiError("private-token", response)
    backend = SearchBackend(
        MeilisearchSettings(enabled=True), Credentials({}), client=cast(Client, client)
    )
    assert not backend.available()
    assert "private-token" not in caplog.text


def test_writer_serialization_and_concurrent_publication(database: Database) -> None:
    """A newer desired version cannot be acknowledged by completion of an older task."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    namespace = fixture.writer.identity()
    with Ownership(database).search(namespace):
        with pytest.raises(OwnershipUnavailable):
            with Ownership(database).search(namespace, timeout=0):
                pytest.fail("A second writer acquired the same index")
    original = fixture.add

    def changing(payload: bytes, primary_key: str) -> SimpleNamespace:
        fixture.publication.publish(
            [fixture.publication.record("one", {"id": "one", "content": "newer"})]
        )
        return original(payload, primary_key)

    fixture.index.add_documents_json.side_effect = changing
    result = fixture.writer.sync()
    assert result["remaining"] == 1
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.desired != state.confirmed
    fixture.index.add_documents_json.side_effect = original
    assert fixture.writer.sync()["remaining"] == 0


def test_missing_task_history_and_lost_submission_recover(database: Database) -> None:
    """Recover committed remote data even when the process lost the submission response."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    original = fixture.add

    def interrupted(payload: bytes, primary_key: str) -> SimpleNamespace:
        original(payload, primary_key)
        raise MeilisearchCommunicationError("response lost")

    fixture.index.add_documents_json.side_effect = interrupted
    with pytest.raises(SearchUnavailable):
        fixture.writer.sync()
    fixture.backend.retry_at = 0
    fixture.index.add_documents_json.side_effect = original
    assert fixture.writer.sync()["indexed"] == 0
    with database.transaction() as session:
        state = session.get(SearchIndexRow, 1)
        assert state is not None
        state.task_id = 876
        state.action = "clear"
        state.submitted = {}
    response = cast(
        Response, Mock(spec=Response, status_code=404, text=b'{"code":"task_not_found"}'.decode())
    )
    fixture.client.get_task.side_effect = MeilisearchApiError("missing", response)
    assert fixture.writer.sync()["indexed"] == 0
    assert fixture.documents


def test_failed_publication_rolls_back_index_intent(database: Database) -> None:
    """Desired state must not outlive a rolled-back publication transaction."""
    fixture = SearchFixture(database)
    with pytest.raises(Exception):
        fixture.publication.publish(
            [fixture.publication.record("bad", {"id": "bad", "wrong": "field"})]
        )
    with database.read() as session:
        assert session.scalar(select(RecordRow)) is None
        assert session.scalar(select(SearchRecordRow)) is None


def test_restored_server_task_id_cannot_acknowledge_unrelated_work(database: Database) -> None:
    """A reused task number with a different timestamp requires remote reconciliation."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    fixture.writer.sync()
    with database.transaction() as session:
        index = session.get(SearchIndexRow, 1)
        assert index is not None
        index.task_id, index.action = 1, "clear"
        index.task_stamp = "2020-01-01T00:00:00+00:00"
    assert fixture.writer.sync()["indexed"] == 0
    assert fixture.documents


def test_missing_parent_is_explicit_and_context_bytes_are_bounded(database: Database) -> None:
    """Return available ancestry with explicit source-parent evidence and no silent truncation."""
    from .browse_support import BrowseFixture

    fixture = SearchFixture(database)
    data = BrowseFixture(database)
    data.publish(
        [
            data.record(
                "orphan",
                kind="comment",
                parent=data.identity("uncollected"),
                root=data.identity("uncollected"),
                unavailable=True,
            )
        ]
    )
    fixture.writer.sync()
    fixture.index.search.return_value = {
        "hits": list(fixture.documents.values()),
        "estimatedTotalHits": 1,
    }
    reader = SearchReader(database, fixture.backend)
    result = reader.query(SearchQuery(mode="new_in_context"))
    assert result.records is not None
    assert result.records.records[0].record.parent_unavailable_reason == "unavailable"
    with pytest.raises(AudreError, match="byte limit"):
        reader.query(SearchQuery(mode="new_in_context", max_response_bytes=1024))


def test_projection_full_payload_identity_and_state(database: Database) -> None:
    """Index text beyond display previews and commit desired state with the source record."""
    fixture = SearchFixture(database)
    text = "x" * 6000 + "hidden needle"
    fixture.publication.publish([fixture.publication.record("one", {"id": "one", "content": text})])
    with database.read() as session:
        record = session.scalar(select(RecordRow))
        assert record is not None
        document = SearchProjection.document(record)
        state = session.get(SearchRecordRow, record.id)
        assert state is not None and state.desired == document["fingerprint"]
        assert "hidden needle" in str(document["text"])
        assert document["kind"] == "record"
        identifier = record.id
    fixture.writer.sync()
    fixture.publication.publish(
        [fixture.publication.record("one", {"id": "one", "content": "changed"})]
    )
    with database.read() as session:
        state = session.get(SearchRecordRow, identifier)
        assert state is not None and state.desired != state.confirmed
    assert fixture.writer.sync()["indexed"] == 1
    assert fixture.writer.sync()["indexed"] == 0
    assert set(fixture.documents) == {str(identifier)}


def test_sync_loss_orphans_deletion_and_clear(database: Database) -> None:
    """Remote resets and restored stale documents are repaired, with durable deletion intent."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    fixture.writer.sync()
    fixture.documents.clear()
    assert fixture.writer.sync()["indexed"] == 1
    fixture.documents["orphan"] = {"id": "orphan", "fingerprint": "old"}
    assert fixture.writer.sync()["deleted"] == 1
    fixture.writer.clear()
    assert not fixture.documents
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.confirmed is None
    fixture.writer.sync()
    DataService(database).clear("sample", None, lambda summary: True)
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.desired is None
    assert fixture.writer.sync()["deleted"] == 1
    with database.read() as session:
        assert session.scalar(select(SearchRecordRow)) is None


def test_task_failure_timeout_and_recovery(database: Database) -> None:
    """Never acknowledge submitted or failed tasks; persist unfinished tasks for later sync."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    fixture.status = "failed"
    with pytest.raises(SearchUnavailable, match="task failed"):
        fixture.writer.sync()
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.confirmed is None and state.failure
    fixture.status = "processing"
    with pytest.raises(SearchUnavailable, match="unfinished"):
        fixture.writer.sync(seconds=0.15)
    with database.read() as session:
        pending = session.get(SearchIndexRow, 1)
        assert pending is not None and pending.task_id is not None
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.confirmed is None
    fixture.status = "succeeded"
    assert fixture.writer.sync()["indexed"] == 1


def test_failed_clear_preserves_confirmation(database: Database) -> None:
    """A failed destructive remote task cannot clear local acknowledgments."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    fixture.writer.sync()
    fixture.status = "failed"
    with pytest.raises(SearchUnavailable):
        fixture.writer.clear()
    assert fixture.documents
    with database.read() as session:
        state = session.scalar(select(SearchRecordRow))
        assert state is not None and state.confirmed == state.desired


@pytest.mark.parametrize("payload_limit", [10_000, 2_000_000])
def test_payload_batches_and_explicit_oversized_failure(
    database: Database, payload_limit: int
) -> None:
    """Follow server limits above and below local defaults, then recover after a limit change."""
    fixture = SearchFixture(database)
    fixture.payload_limit = payload_limit
    fixture.publication.publish(
        [
            fixture.publication.record(
                str(i), {"id": str(i), "content": "é" * (payload_limit // 3)}
            )
            for i in range(2)
        ]
        + [fixture.publication.record("huge", {"id": "huge", "content": "é" * payload_limit})]
    )
    result = fixture.writer.sync()
    assert result["indexed"] == 2 and result["failed"] == 1
    assert fixture.index.add_documents_json.call_count == 5
    assert all(
        len(call.args[0]) <= payload_limit
        for call in (
            fixture.index.add_documents_json.call_args_list[1],
            fixture.index.add_documents_json.call_args_list[3],
        )
    )
    with database.read() as session:
        failures = list(
            session.scalars(select(SearchRecordRow).where(SearchRecordRow.failure.is_not(None)))
        )
        assert len(failures) == 1 and "not truncated" in str(failures[0].failure)
    fixture.payload_limit *= 4
    assert fixture.writer.sync()["remaining"] == 0
    assert len(fixture.documents) == 3


def test_non_payload_error_does_not_split_batches(database: Database) -> None:
    """Authentication failures retain pending work without triggering payload retries."""
    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record(str(i)) for i in range(2)])
    response = cast(
        Response,
        Mock(
            spec=Response,
            status_code=403,
            text=b'{"code":"invalid_api_key","message":"Invalid key"}'.decode(),
        ),
    )
    fixture.index.add_documents_json.side_effect = MeilisearchApiError("Invalid key", response)
    with pytest.raises(SearchUnavailable):
        fixture.writer.sync()
    assert fixture.index.add_documents_json.call_count == 1
    with database.read() as session:
        assert all(state.confirmed is None for state in session.scalars(select(SearchRecordRow)))


def test_read_scope_staleness_parent_context_and_bounds(database: Database) -> None:
    """Check authoritative fingerprints and full available ancestors with explicit context limits."""
    fixture = SearchFixture(database)
    fixture.publication.publish(
        [fixture.publication.record("parent"), fixture.publication.record("child", parent="parent")]
    )
    fixture.writer.sync()
    with database.read() as session:
        rows = list(session.scalars(select(RecordRow).order_by(RecordRow.id)))
        child_id = rows[1].id
    fixture.index.search.return_value = {
        "hits": [fixture.documents[str(child_id)]],
        "estimatedTotalHits": 1,
    }
    reader = SearchReader(database, fixture.backend)
    result = reader.query(
        SearchQuery(text="child", mode="new_in_context"), allowed_entities=frozenset({"sample"})
    )
    assert result.records is not None
    assert [item.is_match for item in result.records.records] == [False, True]
    assert result.hits[0].record_id == child_id
    assert 'entity IN ["sample"]' in fixture.index.search.call_args.args[1]["filter"]
    with pytest.raises(AudreError, match="limit"):
        reader.query(SearchQuery(mode="new_in_context", max_response_records=1))
    with pytest.raises(AudreError, match="access denied"):
        reader.query(SearchQuery(entities=["hidden"]), allowed_entities=frozenset({"sample"}))
    with pytest.raises(AudreError, match="Permissions changed"):
        reader.query(
            SearchQuery(), allowed_entities=frozenset({"sample"}), reauthorize=lambda: frozenset()
        )
    fixture.publication.publish(
        [fixture.publication.record("child", {"id": "child", "content": "new"}, parent="parent")]
    )
    result = reader.query(SearchQuery())
    assert not result.hits
    assert any("Outdated" in notice for notice in result.notices)


@pytest.mark.parametrize(
    "values",
    [
        {"offset": -1},
        {"page_size": 101},
        {"text": "x" * 2001},
        {"since": "2026-01-01T00:00:00Z", "until": "2025-01-01T00:00:00Z"},
    ],
)
def test_search_request_limits(values: dict[str, object]) -> None:
    """Reject oversized windows and invalid date intervals before making network requests."""
    with pytest.raises(ValidationError):
        SearchQuery.model_validate(values)


def test_final_page_and_plain_excerpt(database: Database) -> None:
    """Server results control pagination beyond 1,000 hits; excerpts contain plain content."""
    fixture = SearchFixture(database)
    fixture.publication.publish(
        [fixture.publication.record("one", {"id": "one", "content": "a garden needle"})]
    )
    fixture.writer.sync()
    fixture.index.search.return_value = {
        "hits": list(fixture.documents.values()),
        "estimatedTotalHits": 2500,
    }
    result = SearchReader(database, fixture.backend).query(
        SearchQuery(text="needle", offset=2499, page_size=20)
    )
    assert fixture.index.search.call_args.args[1]["limit"] == 20
    assert fixture.index.search.call_args.args[1]["offset"] == 2499
    assert result.next_offset is None
    assert result.hits[0].excerpt == "a garden needle"
    fixture.index.search.return_value["estimatedTotalHits"] = 2501
    result = SearchReader(database, fixture.backend).query(SearchQuery(offset=2499, page_size=1))
    assert result.next_offset == 2500


def test_sync_preserves_server_pagination_setting(database: Database) -> None:
    """Updating AUDRE fields leaves the operator's result window untouched."""
    fixture = SearchFixture(database)
    fixture.index.get_settings.return_value = {"pagination": {"maxTotalHits": 2500}}

    def update_settings(settings: dict[str, object]) -> SimpleNamespace:
        """Issue a task without replacing the stored server settings."""
        del settings
        return fixture.task()

    fixture.index.update_settings.side_effect = update_settings
    fixture.writer.sync()
    settings = fixture.index.update_settings.call_args.args[0]
    assert "searchableAttributes" in settings
    assert "pagination" not in settings


def test_upgrade_with_existing_records_builds_missing_state(database: Database) -> None:
    """Applying the search migration preserves published content and sync discovers preexisting rows."""
    from alembic import command

    fixture = SearchFixture(database)
    fixture.publication.publish([fixture.publication.record("one")])
    with database.engine.begin() as connection:
        configuration = database.migration_config()
        configuration.attributes["connection"] = connection
        command.downgrade(configuration, "0009")
    database.upgrade()
    with database.read() as session:
        assert session.scalar(select(RecordRow)) is not None
        assert session.scalar(select(SearchRecordRow)) is None
    assert fixture.writer.sync()["indexed"] == 1
