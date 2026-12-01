"""Verify Reddit scope, explicit parent hierarchy and conservative missing-field handling."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, ConfigurationError
from audre.sites.reddit_data import RedditData, RedditTarget


def post(identifier: str = "abc", posted: str | None = None) -> JsonObject:
    """Represent a source post with allowlisted fields only."""
    return {
        "id": f"t3_{identifier}",
        "subreddit": "r/Fixture",
        "url": f"/r/Fixture/comments/{identifier}/title/",
        "title": "Fixture title",
        "body": "Fixture body",
        "posted": posted,
        "author": "fixture-author",
    }


def comment(identifier: str, parent: str | None = None, depth: int = 0) -> JsonObject:
    """Represent a comment using the nearest observed containing comment as parent."""
    return {
        "id": f"t1_{identifier}",
        "post": "t3_abc",
        "parent": parent,
        "depth": depth,
        "url": f"/r/Fixture/comments/abc/title/{identifier}/",
        "body": f"comment {identifier}",
        "posted": "2026-11-27T19:20:29.853000+0000",
        "author": None,
    }


def test_scoped_posts_nested_replies_and_missing_ancestors() -> None:
    """Unordered nested comments preserve their parent chain; unexplained missing context fails."""
    data = RedditData(RedditTarget("https://www.reddit.com/r/FIXTURE/?utm_source=ignored"))
    source = post()
    outside = post("def") | {"subreddit": "r/Elsewhere", "url": "/r/Elsewhere/comments/def/"}
    data.consume(
        {
            "posts": [source, outside],
            "comments": [
                comment("c", "t1_b", 2),
                comment("b", "t1_a", 1),
                comment("a"),
            ],
            "continuations": [],
        }
    )
    items = data.thread("t3_abc")
    assert [item.id for item in items] == ["t3_abc", "t1_a", "t1_b", "t1_c"]
    assert [item.parent.id if item.parent else None for item in items] == [
        None,
        "t3_abc",
        "t1_a",
        "t1_b",
    ]
    assert items[0].payload["content"] == "Fixture title\n\nFixture body"
    assert items[0].posted_at is None
    assert items[1].posted_at == datetime(2026, 11, 27, 19, 20, 29, 853000, UTC)
    assert "author" not in items[1].payload
    data.consume(
        {
            "posts": [],
            "comments": [comment("orphan", None, 2), comment("missing") | {"body": None}],
            "continuations": [],
        }
    )
    with pytest.raises(AudreError, match="unresolved ancestry"):
        data.thread("t3_abc")
    assert data.target.url == "https://www.reddit.com/r/fixture/"
    assert data.target.post_id("https://evil.test/r/fixture/comments/abc/") is None
    assert data.target.post_id("https://u:p@www.reddit.com/r/fixture/comments/abc/") is None
    assert data.target.post_id("/r/Elsewhere/comments/abc/") is None
    assert data.target.source_url(str(source["url"]) + "?track=1", "t3_abc").endswith("/title/")


def test_incremental_comment_changes_and_rejected_ambiguity() -> None:
    """Merge newly loaded descendants while failing identity, timestamp and source-shape errors."""
    data = RedditData(RedditTarget("https://www.reddit.com/r/fixture/"))
    data.consume({"posts": [post()], "comments": [comment("a")], "continuations": []})
    data.consume({"posts": [], "comments": [comment("b", "t1_a", 1)], "continuations": []})
    assert len(data.thread("t3_abc")) == 3
    with pytest.raises(AudreError, match="conflicting parent"):
        data.consume({"posts": [], "comments": [comment("b", None)], "continuations": []})
    with pytest.raises(AudreError, match="identity"):
        data.consume({"posts": [post() | {"id": "t3_other"}], "comments": [], "continuations": []})
    with pytest.raises(AudreError, match="structure"):
        data.consume({"posts": [{"id": "x"}], "comments": [], "continuations": []})
    with pytest.raises(AudreError, match="thread source structure"):
        data.consume({"posts": [], "comments": [], "continuations": []}, expected_post="t3_abc")
    data.consume({"posts": [], "comments": [comment("b", "t1_a", 0)], "continuations": []})
    focused = {item.id: item for item in data.thread("t3_abc")}["t1_b"]
    assert focused.kind == "reply" and focused.parent is not None
    assert focused.parent.id == "t1_a"
    data.consume({"posts": [], "comments": [comment("explicit", "t3_abc", 4)], "continuations": []})
    explicit = {item.id: item for item in data.thread("t3_abc")}["t1_explicit"]
    assert explicit.kind == "comment" and explicit.parent is not None
    assert explicit.parent.id == "t3_abc"
    for timestamp in ("2026-01-01T01:00:00", "not-a-date"):
        with pytest.raises(AudreError, match="timestamp"):
            data.timestamp(timestamp)
    for url in (
        "https://www.reddit.com/r/fixture/comments/abc/",
        "https://www.reddit.com:bad/r/a/",
        "https://example.org/r/a/",
    ):
        with pytest.raises(ConfigurationError):
            RedditTarget(url)


def test_published_reddit_urls_are_stable_across_source_views() -> None:
    """Alternate title slugs and subreddit casing cannot create record updates."""
    target = RedditTarget("https://www.reddit.com/r/fixture/")
    for slug in ("source_title", "comment"):
        post_url = f"/r/Fixture/comments/abc/{slug}/"
        assert target.record_url(post_url, "t3_abc") == target.url + "comments/abc/"
        assert target.record_url(post_url + "def/?context=3", "t3_abc", "t1_def") == (
            target.url + "comments/abc/comment/def/"
        )
    with pytest.raises(AudreError, match="comment URL contradicts"):
        target.record_url("/r/fixture/comments/abc/title/other/", "t3_abc", "t1_def")


def test_complete_reddit_thread_preserves_deep_ancestry() -> None:
    """Deep explicit parent chains are all emitted, including a source-supplied root parent."""
    data = RedditData(RedditTarget("https://www.reddit.com/r/fixture/"))
    comments = [
        comment(f"c{index}", f"t1_c{index - 1}" if index else "t3_abc", index)
        for index in range(80)
    ]
    data.consume({"posts": [post()], "comments": list(reversed(comments)), "continuations": []})
    items = data.thread("t3_abc")
    assert len(items) == 81
    assert items[-1].parent is not None and items[-1].parent.id == "t1_c78"
    assert items[-1].root is not None and items[-1].root.id == "t3_abc"


def test_deleted_parent_preserves_readable_reply_without_fabricated_record() -> None:
    """A source-confirmed tombstone supplies identity and scope, never invented parent text."""
    data = RedditData(RedditTarget("https://www.reddit.com/r/fixture/"))
    deleted = comment("deleted") | {"url": None, "body": None, "unavailable": "deleted"}
    source: JsonObject = {
        "posts": [post()],
        "comments": [deleted, comment("reply", "t1_deleted", 1), comment("nested", "t1_reply", 2)],
        "continuations": [],
    }
    data.consume(source)
    items = data.thread("t3_abc")
    assert [item.id for item in items] == ["t3_abc", "t1_reply", "t1_nested"]
    reply = items[1]
    assert reply.parent is not None and reply.parent.id == "t1_deleted"
    assert reply.root is not None and reply.root.id == "t3_abc"
    assert reply.parent_unavailable_reason == "deleted" and reply.parent_verified_at is not None
    assert items[2].parent_unavailable_reason is None
    data.consume({"posts": [], "comments": [deleted | {"body": "[deleted]"}], "continuations": []})
    restored = {item.id: item for item in data.thread("t3_abc")}
    assert restored["t1_deleted"].payload["content"] == "[deleted]"
    assert restored["t1_reply"].parent_unavailable_reason is None
    cyclic = RedditData(data.target)
    cyclic.consume(
        {
            "posts": [post()],
            "comments": [
                deleted | {"parent": "t1_reply", "depth": 2},
                comment("reply", "t1_deleted", 1),
            ],
            "continuations": [],
        }
    )
    with pytest.raises(AudreError, match="cyclic source ancestry"):
        cyclic.thread("t3_abc")
    with pytest.raises(AudreError, match="source URL"):
        data.consume(
            {"posts": [], "comments": [comment("unknown") | {"url": None}], "continuations": []}
        )


def test_complete_reddit_thread_requires_context_and_can_refine_unknown_parent() -> None:
    """Partial navigation may reveal a parent later, but cannot silently publish an orphan."""
    data = RedditData(RedditTarget("https://www.reddit.com/r/fixture/"))
    data.consume({"posts": [post()], "comments": [comment("reply", None, 2)], "continuations": []})
    with pytest.raises(AudreError, match="unresolved ancestry"):
        data.thread("t3_abc")
    data.consume(
        {
            "posts": [],
            "comments": [comment("parent"), comment("reply", "t1_parent", 1)],
            "continuations": [],
        }
    )
    data.consume({"posts": [], "comments": [comment("reply", None, 1)], "continuations": []})
    items = data.thread("t3_abc")
    assert len(items) == 3
    assert items[-1].parent is not None and items[-1].parent.id == "t1_parent"


def test_reddit_orphan_discard_retains_resolved_siblings_and_reports_missing_ancestor() -> None:
    """Discard unresolved branches explicitly without hiding cycles or unreadable source bodies."""
    data = RedditData(RedditTarget("https://www.reddit.com/r/fixture/"))
    data.consume(
        {
            "posts": [post()],
            "comments": [
                comment("good"),
                comment("orphan", "t1_missing", 1),
                comment("child", "t1_orphan", 2),
                comment("unknown", None, 2),
            ],
            "continuations": [],
        }
    )
    discarded: dict[str, str | None] = {}
    items = data.thread("t3_abc", discarded=discarded)
    assert [item.id for item in items] == ["t3_abc", "t1_good"]
    assert discarded == {"t1_orphan": "t1_missing", "t1_child": "t1_missing", "t1_unknown": None}
    data.consume({"posts": [], "comments": [comment("missing")], "continuations": []})
    discarded = {}
    assert {item.id for item in data.thread("t3_abc", discarded=discarded)} == {
        "t3_abc",
        "t1_good",
        "t1_missing",
        "t1_orphan",
        "t1_child",
    }
    assert discarded == {"t1_unknown": None}
    data.consume({"posts": [], "comments": [comment("bad") | {"body": None}], "continuations": []})
    with pytest.raises(AudreError, match="unreadable"):
        data.thread("t3_abc", discarded={})
    data.consume({"posts": [], "comments": [comment("cycle", "t1_cycle", 1)], "continuations": []})
    with pytest.raises(AudreError, match="cyclic"):
        data.thread("t3_abc", discarded={})
