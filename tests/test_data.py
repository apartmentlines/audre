"""Verify scoped data clearing, rollback, ownership and retained history."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from audre.domain.errors import ConfigurationError
from audre.storage.browse_catalog import BrowseCatalog
from audre.storage.data import DataService, DataSummary
from audre.storage.database import Database
from audre.storage.locks import Ownership, OwnershipUnavailable
from audre.storage.tables import EntityRow, EntitySchemaRow, PublicationRow, RecordRow, RevisionRow
from .test_retrieval_tracking import NOW, TrackingFixture
from .test_publication import Worker


def test_clear_alias_removes_only_its_scope_and_allows_fresh_collection(database: Database) -> None:
    """Clear a complete hierarchy and checkpoints while retaining another entity and target."""
    data = TrackingFixture(database)
    data.entity.tracking_policy = "version"
    data.publish(data.collection())
    changed = data.collection(run_start=NOW + timedelta(hours=1))
    changed.records[0].source_modified_at = NOW
    data.publish(changed)
    other_target = TrackingFixture(database, community="other")
    other_target.publish(other_target.collection())
    other_entity = TrackingFixture(database, entity="other")
    other_entity.publish(other_entity.collection())
    service = DataService(database)
    assert service.list() == [
        {"entity": "discussion", "records": 4},
        {"entity": "other", "records": 2},
    ]
    summary = service.show("discussion", data.scope.target.rstrip("/"))
    assert summary.target == data.scope.target
    assert summary.counts.records == 2
    assert summary.counts.revisions > 0
    assert summary.counts.observations == 4
    assert summary.counts.feed_checkpoints == 2
    assert summary.counts.target_aliases == 1
    assert summary.counts.targets == 1 and summary.counts.target_metrics == 2
    assert summary.last_collection_at == changed.completion.run_start
    previews: list[DataSummary] = []

    def approve(preview: DataSummary) -> bool:
        previews.append(preview)
        assert service.show("discussion").counts.records == 4
        with pytest.raises(OwnershipUnavailable):
            with Ownership(database).publication(["discussion"], timeout=0):
                pass
        return True

    removed = service.clear("discussion", data.scope.target.rstrip("/"), approve)
    assert removed == summary == previews[0]
    assert service.show("discussion").targets == [other_target.scope.target]
    assert service.show("other").counts.records == 2
    for entity in ("discussion", "other"):
        remaining = service.show(entity).counts
        assert remaining.targets == remaining.target_metrics == 1
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(PublicationRow)) == 4
        assert session.scalar(select(func.count()).select_from(EntitySchemaRow)) == 2
        assert session.scalar(select(func.count()).select_from(RevisionRow)) == 0
    result = data.publish(data.collection())
    assert result.inserted == 2 and result.updated == 0


def test_whole_entity_empty_targets_decline_and_invalid_selection(database: Database) -> None:
    """Empty feeds remain manageable and rejected scopes never broaden deletion."""
    data = TrackingFixture(database)
    data.publish(data.collection(empty=True))
    service = DataService(database)
    before = service.show("discussion")
    assert before.counts.records == 0 and before.counts.feed_checkpoints == 2
    assert before.targets == [data.scope.target]
    assert service.clear("discussion", None, lambda preview: False) is None
    assert service.show("discussion") == before
    for entity, target in (("missing", None), ("discussion", "missing")):
        with pytest.raises(ConfigurationError, match="Unknown stored"):
            service.clear(entity, target, lambda preview: pytest.fail("Invalid scope prompted"))
    assert service.clear("discussion", None, lambda preview: True) == before
    assert service.show("discussion").counts.model_dump() == {
        "records": 0,
        "revisions": 0,
        "observations": 0,
        "feed_checkpoints": 0,
        "target_aliases": 0,
        "targets": 0,
        "target_metrics": 0,
    }
    assert service.show("discussion").targets == []
    assert service.list() == [{"entity": "discussion", "records": 0}]
    with database.read() as session:
        assert session.get(EntityRow, "discussion") is not None


def test_clear_rolls_back_all_deletions(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure after deletion rolls back records, relationships and coverage together."""
    data = TrackingFixture(database)
    data.publish(data.collection())
    service = DataService(database)
    before = service.show("discussion")
    delete_scope = service.delete_scope

    def fail(session: Session, entity: str, target: str | None) -> None:
        delete_scope(session, entity, target)
        raise RuntimeError("injected failure")

    monkeypatch.setattr(service, "delete_scope", fail)
    with pytest.raises(RuntimeError, match="injected"):
        service.clear("discussion", None, lambda preview: True)
    assert service.show("discussion") == before
    with database.read() as session:
        child = session.scalar(select(RecordRow).where(RecordRow.parent_id.is_not(None)))
        assert child is not None


def test_clear_refuses_publication_owned_by_another_process(database: Database) -> None:
    """Use the real cross-process lock before even displaying a deletion prompt."""
    data = TrackingFixture(database)
    data.publish(data.collection())
    worker = Worker(database, "publication")
    try:
        assert worker.line() == "ready"
        with pytest.raises(OwnershipUnavailable):
            DataService(database).clear(
                "discussion", None, lambda preview: pytest.fail("An owned scope prompted")
            )
        worker.finish()
    finally:
        worker.stop()
    assert DataService(database).show("discussion").counts.records == 2


def test_clear_refuses_cross_target_parent_links(database: Database) -> None:
    """An unexpected cross-target child cannot silently expand a target deletion."""
    data = TrackingFixture(database)
    data.publish(data.collection())
    with database.transaction() as session:
        child = session.scalar(select(RecordRow).where(RecordRow.parent_id.is_not(None)))
        assert child is not None
        child.target = "different"
    service = DataService(database)
    with pytest.raises(ConfigurationError, match="whole entity"):
        service.clear("discussion", data.scope.target, lambda preview: True)
    assert service.show("discussion").counts.records == 2
    service.clear("discussion", None, lambda preview: True)
    assert service.show("discussion").counts.records == 0


@pytest.mark.parametrize("empty", [False, True])
def test_clear_invalidates_cached_summaries_without_new_publication(
    database: Database, empty: bool
) -> None:
    """Removing an older target must refresh summaries even if the watermark stays fixed."""
    data = TrackingFixture(database)
    data.publish(data.collection(empty=empty))
    other = TrackingFixture(database, community="other")
    other.publish(other.collection())
    catalog = BrowseCatalog({})
    with database.read() as session:
        watermark = catalog.watermark(session, "discussion")
        before = catalog.summary(session, "discussion", data.scope.target, watermark)
        assert before.last_observed is not None
    DataService(database).clear("discussion", data.scope.target, lambda preview: True)
    with database.read() as session:
        assert catalog.watermark(session, "discussion") == watermark
        after = catalog.summary(session, "discussion", data.scope.target, watermark)
        assert after.records == 0 and after.last_observed is None and not after.feed_only
