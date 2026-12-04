"""Prove atomic publication and resource ownership across actual processes."""

from __future__ import annotations

import json
import os
import selectors
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event as Cancellation
from typing import Literal
from uuid import uuid4

import pytest
from sqlalchemy import URL, func, select
from sqlalchemy.orm import Session

from audre.domain.contracts import (
    AttemptId,
    CollectedRecord,
    Entity,
    IdentityDefinition,
    JsonObject,
    RunId,
)
from audre.domain.errors import AudreError
from audre.plans.temporary import TemporaryWorkspace
from audre.storage.database import Database
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.publication import PublicationContext, PublicationResult, Publisher
from audre.storage.tables import PublicationRow, RecordObservationRow, RecordRow, RevisionRow


class PublicationFixture:
    """Build canonical generic records and provenance for publication scenarios."""

    def __init__(self, database: Database) -> None:
        self.database: Database = database
        self.publisher: Publisher = Publisher(database)
        self.entity: Entity = Entity(
            name="sample",
            display_name="Sample",
            identity=IdentityDefinition(fields=["id"]),
            payload_schema={
                "type": "object",
                "required": ["id", "content"],
                "properties": {
                    "id": {"type": "string"},
                    "content": {"type": ["string", "null"]},
                    "note": {"type": "string"},
                },
                "additionalProperties": False,
            },
        )
        self.now: datetime = datetime.now(UTC)

    def context(self, profile: str = "default") -> PublicationContext:
        """Return a fresh attempt in a fresh run without creating audit dependencies."""
        return PublicationContext(
            run_id=RunId(value=uuid4()),
            attempt_id=AttemptId(value=uuid4()),
            profile=profile,
            plan="collect",
        )

    def record(
        self, identity: str, payload: JsonObject | None = None, parent: str | None = None
    ) -> CollectedRecord:
        """Return a canonically identified root or nested observation."""
        return CollectedRecord(
            entity="sample",
            source_identity=json.dumps([identity], separators=(",", ":")),
            source_parent_identity=json.dumps([parent], separators=(",", ":")) if parent else None,
            target="example",
            retrieved_at=self.now,
            payload=(
                payload
                if payload is not None
                else {"id": identity, "content": f"content {identity}"}
            ),
        )

    def publish(self, records: list[CollectedRecord], profile: str = "default") -> None:
        """Commit observations with current entity policy and a new attempt ID."""
        self.publisher.publish(records, {"sample": self.entity}, self.context(profile), self.now)

    def worker_input(self, path: Path, records: list[CollectedRecord]) -> Path:
        """Write safe process-fixture input using the actual public contracts."""
        path.write_text(
            json.dumps(
                {
                    "entity": self.entity.model_dump(mode="json"),
                    "records": [record.model_dump(mode="json") for record in records],
                    "context": self.context().model_dump(mode="json"),
                }
            )
        )
        return path


class Worker:
    """Manage child processes with bounded observations and guaranteed cleanup."""

    def __init__(self, database: Database, action: str, *arguments: str) -> None:
        self.process: subprocess.Popen[bytes] = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).parent / "workers" / "storage_worker.py"),
                action,
                "--database",
                str(database.engine.url.database),
                *arguments,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )

    def line(self) -> str:
        """Wait at most ten seconds for a specific live child boundary."""
        assert self.process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            if not selector.select(10):
                self.stop()
                raise AssertionError("Worker did not reach the expected boundary")
        value = self.process.stdout.readline().decode().strip()
        if not value:
            output = self.process.communicate(timeout=10)
            raise AssertionError(f"Worker exited before readiness: {output}")
        return value

    def finish(self, expected_status: int = 0) -> None:
        """Release a waiting process and verify its terminal outcome."""
        output = self.process.communicate(b"release\n", timeout=10)
        assert self.process.returncode == expected_status, output

    def stop(self) -> None:
        """Kill only this test-owned child if it is still live, then reap it."""
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate(timeout=10)


@pytest.fixture
def publication(database: Database) -> PublicationFixture:
    """Give each scenario a migrated file-backed database."""
    return PublicationFixture(database)


def test_profiles_share_identity_and_parent_hierarchy(publication: PublicationFixture) -> None:
    """A second profile reuses records and can add replies to published parents."""
    publication.publish([publication.record("post"), publication.record("comment", parent="post")])
    publication.publish(
        [publication.record("post"), publication.record("reply", parent="comment")], "second"
    )
    with publication.database.read() as session:
        rows = list(session.scalars(select(RecordRow).order_by(RecordRow.id)))
        assert len(rows) == 3 and rows[2].parent_id == rows[1].id
        assert rows[1].parent_id == rows[0].id
        assert session.scalar(select(func.count()).select_from(RecordObservationRow)) == 4
        assert set(session.scalars(select(PublicationRow.profile))) == {"default", "second"}


@pytest.mark.parametrize("policy", ["skip", "update", "version"])
def test_tracking_policies_omission_null_and_noop(
    publication: PublicationFixture, policy: Literal["skip", "update", "version"]
) -> None:
    """Only changed merged content versions; omitted fields and first publication survive."""
    publication.entity.tracking_policy = policy
    publication.publish(
        [publication.record("1", {"id": "1", "content": "original", "note": "retained"})]
    )
    original_time = publication.now
    publication.now += timedelta(days=1)
    publication.publish([publication.record("1", {})])
    publication.publish([publication.record("1", {"content": None})])
    with publication.database.read() as session:
        row = session.scalar(select(RecordRow))
        assert row is not None and row.payload["note"] == "retained"
        assert row.first_published_at == original_time
        assert row.payload["content"] == ("original" if policy == "skip" else None)
        assert row.content_changed_at == (original_time if policy == "skip" else publication.now)
        revisions = list(session.scalars(select(RevisionRow)))
        assert len(revisions) == (1 if policy == "version" else 0)
        if revisions:
            assert revisions[0].snapshot["payload"] == {
                "id": "1",
                "content": "original",
                "note": "retained",
            }


def test_entire_plan_rolls_back_and_prior_plan_survives(publication: PublicationFixture) -> None:
    """A missing parent after earlier writes rolls back the whole new publication."""
    publication.publish([publication.record("prior")])
    with pytest.raises(AudreError, match="Parent must"):
        publication.publish(
            [publication.record("new"), publication.record("orphan", parent="missing")]
        )
    with publication.database.read() as session:
        assert list(session.scalars(select(RecordRow.source_identity))) == ['["prior"]']
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 1
        assert session.scalar(select(func.count()).select_from(RecordObservationRow)) == 1


def test_multi_entity_publication_rolls_back_together(publication: PublicationFixture) -> None:
    """An invalid record in a second entity cannot leave the first entity partially committed."""
    other = publication.entity.model_copy(update={"name": "other"})
    invalid = publication.record("invalid", {"id": "invalid"}).model_copy(
        update={"entity": "other"}
    )
    with pytest.raises(AudreError, match="invalid payload"):
        publication.publisher.publish(
            [publication.record("valid"), invalid],
            {"sample": publication.entity, "other": other},
            publication.context(),
            publication.now,
        )
    with publication.database.read() as session:
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 0
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 0


def test_omitted_source_metadata_survives_partial_update(publication: PublicationFixture) -> None:
    """A partial payload update neither detaches a child nor clears an unobserved source date."""
    child = publication.record("child", parent="root")
    child.source_posted_at = publication.now - timedelta(days=3)
    publication.publish([publication.record("root"), child])
    partial = CollectedRecord(
        entity="sample",
        source_identity=child.source_identity,
        target="example",
        retrieved_at=publication.now,
        payload={"content": "changed"},
    )
    publication.publish([partial])
    with publication.database.read() as session:
        stored = session.scalar(
            select(RecordRow).where(RecordRow.source_identity == child.source_identity)
        )
        assert stored is not None and stored.parent_id is not None
        assert stored.source_parent_identity == child.source_parent_identity
        assert stored.source_posted_at == child.source_posted_at


def test_cycles_missing_parents_and_cross_entity_links(publication: PublicationFixture) -> None:
    """Cycles and children collected before their parents cannot reach published data."""
    with pytest.raises(AudreError, match="collected earlier"):
        publication.publish(
            [publication.record("child", parent="parent"), publication.record("parent")]
        )
    publication.publish([publication.record("root"), publication.record("child", parent="root")])
    with pytest.raises(AudreError, match="cycle"):
        publication.publish([publication.record("root", parent="child")])
    other = publication.entity.model_copy(update={"name": "other"})
    child = publication.record("alien", parent="root").model_copy(update={"entity": "other"})
    with pytest.raises(AudreError, match="in this entity"):
        publication.publisher.publish(
            [child], {"other": other}, publication.context(), publication.now
        )


def test_digest_collision_and_cancellation(
    publication: PublicationFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bounded identity index cannot silently conflate records; cancellation publishes nothing."""

    def colliding_digest(identity: str) -> str:
        """Force distinct identities to share one digest."""
        del identity
        return "a" * 64

    monkeypatch.setattr(publication.publisher, "digest", colliding_digest)
    publication.publish([publication.record("one")])
    with pytest.raises(AudreError, match="digest collision"):
        publication.publish([publication.record("two")])
    cancellation = Cancellation()
    cancellation.set()
    with pytest.raises(AudreError, match="cancelled"):
        publication.publisher.publish(
            [publication.record("three")],
            {"sample": publication.entity},
            publication.context(),
            publication.now,
            cancellation=cancellation,
        )


def test_cancellation_after_staged_write_rolls_back(
    publication: PublicationFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancellation observed after a real INSERT discards the complete transaction."""
    cancellation = Cancellation()
    reconcile = publication.publisher.reconcile

    def cancel_after_write(
        session: Session,
        record: CollectedRecord,
        entity: Entity,
        result: PublicationResult,
        now: datetime,
    ) -> None:
        """Inject cancellation immediately after a staged record and tracking write."""
        reconcile(session, record, entity, result, now)
        cancellation.set()

    monkeypatch.setattr(publication.publisher, "reconcile", cancel_after_write)
    with pytest.raises(AudreError, match="cancelled"):
        publication.publisher.publish(
            [publication.record("cancelled")],
            {"sample": publication.entity},
            publication.context(),
            publication.now,
            cancellation=cancellation,
        )
    with publication.database.read() as session:
        assert session.scalar(select(func.count()).select_from(RecordRow)) == 0
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 0


def test_process_profile_browser_ownership_and_death(database: Database, tmp_path: Path) -> None:
    """A live owner is declined immediately; process death releases ownership without PID guessing."""
    profile = tmp_path / "profiles" / "default.toml"
    profile.parent.mkdir()
    profile.write_text("profile fixture")
    alias = tmp_path / "alias"
    alias.symlink_to(profile.parent, target_is_directory=True)
    ownership = Ownership(database)
    for action, resource in (("profile", profile), ("browser", tmp_path / "browser")):
        worker = Worker(database, action, "--resource", str(resource))
        try:
            assert worker.line() == "ready"
            started = time.monotonic()
            with pytest.raises(OwnershipUnavailable):
                if action == "profile":
                    with ownership.profile(alias / "default.toml"):
                        pytest.fail("profile overlapped")
                else:
                    with ownership.browser(resource):
                        pytest.fail("browser overlapped")
            assert time.monotonic() - started < 1
        finally:
            worker.stop()
        lease = ownership.profile(profile) if action == "profile" else ownership.browser(resource)
        with lease:
            pass


def test_database_ownership_cannot_be_bypassed_by_aliases(
    database: Database, tmp_path: Path
) -> None:
    """Database inode locking coordinates processes even with a hard-linked SQLite path."""
    hardlink = tmp_path / "alias.sqlite3"
    os.link(str(database.engine.url.database), hardlink)
    alias_db = Database(URL.create("sqlite", database=str(hardlink)))
    worker = Worker(database, "publication")
    try:
        assert worker.line() == "ready"
        with pytest.raises(OwnershipUnavailable):
            with Ownership(alias_db).publication(["sample"], timeout=0):
                pytest.fail("entity write ownership overlapped")
    finally:
        worker.stop()
        alias_db.close()
    with Ownership(database).publication(["sample"], timeout=0):
        pass


def test_process_crash_has_no_partial_visibility(
    publication: PublicationFixture, tmp_path: Path
) -> None:
    """A process dying after INSERT exposes neither partial records nor tracking/provenance."""
    publication.publish([publication.record("prior")])
    data = publication.worker_input(tmp_path / "crash.json", [publication.record("partial")])
    worker = Worker(publication.database, "crash", "--input", str(data))
    try:
        assert worker.line() == "ready"
        assert worker.line() == "staged"
        with publication.database.read() as session:
            assert list(session.scalars(select(RecordRow.source_identity))) == ['["prior"]']
        worker.finish(expected_status=23)
    finally:
        worker.stop()
    publication.publish([publication.record("fresh")])
    with publication.database.read() as session:
        assert set(session.scalars(select(RecordRow.source_identity))) == {'["prior"]', '["fresh"]'}
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 2


def test_waiting_collector_reconciles_current_committed_values(
    publication: PublicationFixture, tmp_path: Path
) -> None:
    """A collector prepared earlier preserves another writer's committed fields after waiting."""
    publication.publish([publication.record("1", {"id": "1", "content": "old", "note": "old"})])
    data = publication.worker_input(
        tmp_path / "update.json", [publication.record("1", {"content": "collected"})]
    )
    with Ownership(publication.database).publication(["sample"]):
        worker = Worker(publication.database, "publish", "--input", str(data))
        assert worker.line() == "ready"
        with publication.database.transaction() as session:
            row = session.scalar(select(RecordRow))
            assert row is not None
            row.payload = {"id": "1", "content": "old", "note": "concurrent writer"}
    try:
        assert worker.line() == "committed"
        worker.finish()
    finally:
        worker.stop()
    with publication.database.read() as session:
        row = session.scalar(select(RecordRow))
        assert row is not None
        assert row.payload == {"id": "1", "content": "collected", "note": "concurrent writer"}


def test_temporary_cleanup_preserves_live_owners(database: Database, tmp_path: Path) -> None:
    """Only dead attempt material is discarded; later attempts use fresh directories."""
    cache = tmp_path / "cache"
    worker = Worker(database, "temporary", "--resource", str(cache))
    try:
        abandoned = Path(worker.line())
        assert TemporaryWorkspace.cleanup_abandoned(cache) == []
    finally:
        worker.stop()
    assert TemporaryWorkspace.cleanup_abandoned(cache) == [abandoned]
    assert not abandoned.exists()
    with TemporaryWorkspace(cache) as fresh:
        assert fresh != abandoned
        (fresh / "work.json").write_text("temporary")
    assert not fresh.exists()
