"""Verify Reddit scope, explicit parent hierarchy and conservative missing-field handling."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, ConfigurationError
from audre.sites.reddit_collection import RedditCollectionSettings, RedditCollector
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
    """Unordered nested comments preserve their parent chain; missing ancestors remain omitted."""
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
                comment("orphan", None, 2),
                comment("missing") | {"body": None},
            ],
            "continuations": [],
        }
    )
    items, omitted = data.thread("t3_abc", 10)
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
    assert omitted == 2
    assert len(data.thread("t3_abc", 1)[0]) == 2
    assert len(data.thread("t3_abc", 0)[0]) == 1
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
    assert len(data.thread("t3_abc", 10)[0]) == 3
    with pytest.raises(AudreError, match="conflicting parent"):
        data.consume({"posts": [], "comments": [comment("b", None)], "continuations": []})
    with pytest.raises(AudreError, match="identity"):
        data.consume({"posts": [post() | {"id": "t3_other"}], "comments": [], "continuations": []})
    with pytest.raises(AudreError, match="structure"):
        data.consume({"posts": [{"id": "x"}], "comments": [], "continuations": []})
    with pytest.raises(AudreError, match="thread source structure"):
        data.consume({"posts": [], "comments": [], "continuations": []}, expected_post="t3_abc")
    with pytest.raises(AudreError, match="contradictory"):
        data.consume({"posts": [], "comments": [comment("bad", "t1_a", 0)], "continuations": []})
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


def test_time_ties_unknown_dates_and_old_post_revisits() -> None:
    """Reserve bounded older threads and include ties without claiming chronological coverage."""
    data = RedditData(RedditTarget("https://www.reddit.com/r/fixture/"))
    now = datetime(2026, 11, 28, tzinfo=UTC)
    cutoff = now - timedelta(days=2)
    data.consume(
        {
            "posts": [
                post("a", now.isoformat()),
                post("b", cutoff.isoformat()),
                post("c"),
                post("d", (now - timedelta(days=30)).isoformat()),
            ],
            "comments": [],
            "continuations": [],
        }
    )
    options = RedditCollectionSettings(
        entity="reddit_subreddits",
        max_posts_per_target=4,
        revisit_older_posts=1,
        revisit_urls=["/r/fixture/comments/d/", "/r/fixture/comments/d/"],
    )
    assert RedditCollector.select(data, options, cutoff) == ["t3_a", "t3_b", "t3_c", "t3_d"]
    options.max_posts_per_target = 2
    assert RedditCollector.select(data, options, cutoff) == ["t3_a", "t3_d"]
    options.revisit_urls = ["/r/other/comments/d/"]
    with pytest.raises(ConfigurationError, match="selected subreddit"):
        RedditCollector.select(data, options, cutoff)
