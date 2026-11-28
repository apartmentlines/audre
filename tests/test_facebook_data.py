"""Validate observed Facebook source shapes against synthetic posts and reply trees."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, ConfigurationError
from audre.sites.facebook_data import FacebookData, FacebookTarget


def comment(identifier: str, parent: str | None = None, depth: int = 0) -> JsonObject:
    """Build the public source fields observed in Facebook comment payloads."""
    return {
        "id": f"opaque:{identifier}",
        "legacy_fbid": identifier,
        "depth": depth,
        "body": {"text": f"fixture comment {identifier}"},
        "created_time": 1795824000,
        "comment_direct_parent": {"id": f"opaque:{parent}"} if parent else None,
        "author": {
            "name": "Fixture author",
            "url": "https://www.facebook.com/profile.php?id=42&tracking=ignored",
        },
    }


def story(identifier: str = "10", group: str = "123") -> JsonObject:
    """Use realistic section boundaries without storing private live-page snapshots."""
    return {
        "__typename": "Story",
        "post_id": identifier,
        "creation_time": 1795820400,
        "permalink_url": f"https://www.facebook.com/groups/{group}/posts/{identifier}/?tracking=ignored",
        "feedback": {"id": f"feedback:{identifier}"},
        "encrypted_tracking": "transport metadata",
        "comet_sections": {
            "content": {
                "story": {
                    "post_id": identifier,
                    "target_group": {"id": group},
                    "message": {"text": "Fixture post"},
                    "actors": [
                        {
                            "name": "Fixture poster",
                            "url": "https://www.facebook.com/fixture?tracking=ignored",
                        }
                    ],
                }
            },
            "feedback": {
                "story": {
                    "story_ufi_container": {
                        "story": {
                            "post_id": identifier,
                            "feedback_context": {
                                "interesting_top_level_comments": [
                                    {
                                        "comment": comment("20"),
                                        "relevant_contextual_replies": {
                                            "nodes": [
                                                comment("21", "20", 1),
                                                comment("22", "21", 2),
                                            ]
                                        },
                                    }
                                ]
                            },
                        }
                    }
                }
            },
        },
    }


def test_scoped_stories_and_direct_reply_parents() -> None:
    """Collect only the target's own posts and preserve reply-to-reply relationships."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    source = story()
    source["attached_story"] = story("99")
    data.consume(
        {"require": [[{"data": {"node": source}}, {"data": {"node": story("12", "456")}}]]}
    )
    assert set(data.posts) == {"10"}
    items, skipped = data.thread("10", 50)
    assert skipped == 0
    by_id = {item.id: item for item in items}
    assert by_id["10"].posted_at == datetime.fromtimestamp(1795820400, UTC)
    assert by_id["10"].payload == {
        "id": "10",
        "kind": "post",
        "content": "Fixture post",
        "author": {"name": "Fixture poster", "url": "https://www.facebook.com/fixture"},
    }
    assert by_id["20"].parent is not None and by_id["20"].parent.key == ("post", "10")
    assert by_id["21"].parent is not None and by_id["21"].parent.key == ("comment", "20")
    assert by_id["22"].parent is not None and by_id["22"].parent.key == ("reply", "21")
    assert by_id["20"].payload["author"] == {
        "name": "Fixture author",
        "url": "https://www.facebook.com/profile.php?id=42",
    }
    assert len(data.thread("10", 0)[0]) == 1
    limited, skipped = data.thread("10", 1)
    assert [item.kind for item in limited] == ["post", "comment"]
    assert skipped == 2


def test_response_fragments_omission_and_missing_parent() -> None:
    """Merge incremental comments through scoped feedback IDs; never root an orphan reply."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123"))
    data.consume(story())
    update = comment("20")
    update["body"] = None
    update["author"] = {"name": None}
    response = {
        "data": {
            "node": {
                "id": "feedback:10",
                "comments": {
                    "edges": [
                        {"node": update},
                        {"node": comment("23", "999", 1)},
                        {"node": comment("24")},
                    ]
                },
            }
        }
    }
    data.ingest("for (;;);" + json.dumps(response) + "\n" + json.dumps({"data": {}}))
    items, skipped = data.thread("10", 50)
    assert skipped == 1
    by_id = {item.id: item for item in items}
    assert set(by_id) == {"10", "20", "21", "22", "24"}
    assert by_id["20"].payload["content"] is None
    assert by_id["20"].payload["author"] == {
        "name": None,
        "url": "https://www.facebook.com/profile.php?id=42",
    }
    with pytest.raises(AudreError, match="unreadable source data"):
        data.ingest("not JSON")
    with pytest.raises(AudreError, match="source response reported an error"):
        data.consume({"errors": [{"message": "Fixture source failure"}]})
    with pytest.raises(AudreError, match="conflicting source-post"):
        data.consume(story("11"))


def test_unknown_times_and_ambiguous_structure() -> None:
    """Unknown dates remain unknown; unusable text and contradictory parents fail clearly."""
    assert FacebookData.timestamp(None) is None
    with pytest.raises(AudreError, match="timestamp"):
        FacebookData.timestamp("yesterday")
    with pytest.raises(AudreError, match="timestamp"):
        FacebookData.timestamp(True)
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123"))
    data.consume(
        {"post_id": "10", "permalink_url": "https://www.facebook.com/groups/123/posts/10/"}
    )
    with pytest.raises(AudreError, match="text structure"):
        data.thread("10", 10)
    with pytest.raises(AudreError, match="contradictory"):
        data.consume({"post_id": "10", "comments": [comment("20", "21", 0)]})


def test_group_and_post_url_scope() -> None:
    """Keep collection within the configured group and use stable target representations."""
    target = FacebookTarget("https://www.facebook.com/groups/example/?ref=tracking")
    assert target.url == "https://www.facebook.com/groups/example/"
    assert (
        target.post_id("https://www.facebook.com/groups/example/permalink/123/?ref=tracking")
        == "123"
    )
    assert target.post_id("https://www.facebook.com/groups/other/posts/123/") is None
    assert target.post_id("https://unrelated.example/groups/example/posts/123/") is None
    with pytest.raises(ConfigurationError):
        FacebookTarget("https://unrelated.example/groups/123")
    data = FacebookData(target)
    data.consume({"__typename": "Group", "url": target.url, "id": "123", "story": story()})
    assert data.target.url == "https://www.facebook.com/groups/123/"
    assert set(data.posts) == {"10"}
