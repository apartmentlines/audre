"""Verify complete threads and observation-stable chronological record sweeps."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from audre.domain.browse import BrowseError
from audre.domain.errors import ConfigurationError
from audre.domain.queries import RecordQuery, ThreadQuery
from audre.storage.database import Database
from audre.storage.queries import RecordQueries
from .browse_support import BrowseFixture


@pytest.mark.parametrize("order", ["asc", "desc"])
def test_chronological_ties_nulls_and_concurrent_recollection(
    database: Database, order: str
) -> None:
    """Match order uses frozen observation times even when current dates change between pages."""
    fixture = BrowseFixture(database)
    fixture.publish(
        [
            fixture.record("a", posted=fixture.now),
            fixture.record("b", posted=fixture.now),
            fixture.record("c", posted=fixture.now + timedelta(days=1)),
            fixture.record("unknown"),
        ]
    )
    reader = RecordQueries(database)
    query = RecordQuery.model_validate(
        {"entities": ["discussion"], "order": order, "time_field": "source_posted", "page_size": 1}
    )
    expected = reader.query(query.model_copy(update={"page_size": 50})).records
    first = reader.query(query)
    fixture.now += timedelta(days=5)
    fixture.publish(
        [fixture.record("b", posted=fixture.now), fixture.record("new", posted=fixture.now)]
    )
    actual = list(first.records)
    cursor = first.next_cursor
    while cursor:
        page = reader.query(query.model_copy(update={"cursor": cursor}))
        actual.extend(page.records)
        cursor = page.next_cursor
    assert [item.record.id for item in actual] == [item.record.id for item in expected]
    assert actual[-1].record.payload["id"] == "unknown"
    assert len(actual) == 4
    assert (
        next(item for item in actual if item.record.payload["id"] == "b").record.source_posted_at
        == fixture.now
    )


def test_thread_descendants_context_missing_root_and_selectors(database: Database) -> None:
    """An arbitrary member selects its full discussion, including explicit-root orphan fragments."""
    fixture = BrowseFixture(database)
    root = fixture.identity("post")
    child = fixture.identity("child", "comment")
    fixture.publish(
        [
            fixture.record("post", posted=fixture.now),
            fixture.record("child", kind="comment", parent=root, root=root),
            fixture.record("grandchild", kind="comment", parent=child, root=root),
            fixture.record("sibling", kind="comment", parent=root, root=root),
            fixture.record(
                "fragment",
                kind="comment",
                parent=fixture.identity("missing", "comment"),
                root=root,
                unavailable=True,
            ),
            fixture.record("other"),
        ]
    )
    reader = RecordQueries(database)
    all_records = reader.query(RecordQuery(entities=["discussion"])).records
    ids = {item.record.payload["id"]: item.record.id for item in all_records}
    query = RecordQuery(
        thread=ThreadQuery(entity="discussion", record_id=ids["grandchild"]),
        page_size=2,
        order="asc",
    )
    first = reader.query(query)
    assert first.total_matches == 5 and first.thread_root_unavailable is False
    found = list(first.records)
    cursor = first.next_cursor
    while cursor:
        page = reader.query(query.model_copy(update={"cursor": cursor}))
        found.extend(page.records)
        cursor = page.next_cursor
    assert {str(item.record.payload["id"]) for item in found} == {
        "post",
        "child",
        "grandchild",
        "sibling",
        "fragment",
    }
    assert all(item.is_match for item in found)
    with pytest.raises(ConfigurationError, match="access denied"):
        reader.query(query, allowed_entities=frozenset({"hidden"}))
    for conflicts in (
        {"entities": ["discussion"]},
        {"after_publication": 1},
        {"record_ids": [ids["post"]]},
        {"since": fixture.now},
    ):
        with pytest.raises(ValidationError):
            RecordQuery.model_validate(query.model_dump() | conflicts)
    missing = fixture.identity("missing-post")
    fixture.publish(
        [fixture.record("orphan", kind="comment", parent=missing, root=missing, unavailable=True)]
    )
    orphan = next(
        item
        for item in reader.query(RecordQuery()).records
        if item.record.payload["id"] == "orphan"
    )
    absent = reader.query(
        RecordQuery(thread=ThreadQuery(entity="discussion", record_id=orphan.record.id))
    )
    assert absent.thread_root_unavailable and len(absent.records) == 1
    assert absent.records[0].record.parent_unavailable_reason == "unavailable"


def test_thread_sweep_excludes_late_descendants_and_hidden_entry(database: Database) -> None:
    """A thread continuation retains its horizon while a new sweep sees later replies."""
    fixture = BrowseFixture(database)
    root = fixture.identity("post")
    fixture.publish(
        [fixture.record("post"), fixture.record("child", kind="comment", parent=root, root=root)]
    )
    reader = RecordQueries(database)
    root_id = reader.query(RecordQuery()).records[0].record.id
    request = RecordQuery(thread=ThreadQuery(entity="discussion", record_id=root_id), page_size=1)
    first = reader.query(request)
    fixture.now += timedelta(hours=1)
    fixture.publish([fixture.record("late", kind="comment", parent=root, root=root)])
    second = reader.query(request.model_copy(update={"cursor": first.next_cursor}))
    assert first.total_matches == second.total_matches == 2
    assert second.next_cursor is None and second.next_after_publication is None
    assert reader.query(request).total_matches == 3
    with pytest.raises(BrowseError, match="Thread not found"):
        reader.query(
            RecordQuery(thread=ThreadQuery(entity="other", record_id=root_id)),
            allowed_entities=frozenset({"other"}),
        )
