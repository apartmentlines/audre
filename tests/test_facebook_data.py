"""Validate observed Facebook source shapes against synthetic posts and reply trees."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import JsonValue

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


def menu_less_story() -> JsonObject:
    """Represent the observed terminal connection whose summary omits its supplied comment."""
    node = comment("100")
    node["feedback"] = {
        "replies_fields": {
            "count": 0,
            "total_count": 0,
            "filtering_footer_string": "",
            "has_only_low_quality_comments": False,
        }
    }
    return {
        "post_id": "10",
        "permalink_url": "https://www.facebook.com/groups/123/posts/10/",
        "creation_time": 1795820400,
        "message": {"text": "Fixture post"},
        "feedback": {
            "id": "feedback:10",
            "comment_rendering_instance": {"comments": {"total_count": 0}},
            "comment_rendering_instance_for_feed_location": {
                "selected_intent": {"title": "Most relevant"},
                "intent_selection_footer_string": None,
                "geoblocked_comment_tombstones": [],
                "comments": {
                    "count": 0,
                    "total_count": 0,
                    "filtering_footer_string": "",
                    "edges": [{"node": node}],
                    "page_info": {"has_next_page": False, "has_previous_page": False},
                },
            },
        },
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("has_next_page", True),
        ("has_previous_page", True),
        ("page_info", {}),
        ("total_count", 2),
        ("total_count", True),
        ("count", None),
        ("count", -1),
        ("filtering_footer_string", "Some comments are hidden"),
        ("edges", []),
        ("geoblocked_comment_tombstones", [{}]),
        ("intent_selection_footer_string", "Some comments are unavailable"),
        ("replies_count", 1),
        ("replies_total_count", 1),
        ("replies_filtering_footer_string", "Hidden replies"),
        ("replies_has_only_low_quality_comments", True),
        ("replies_has_only_low_quality_comments", None),
    ],
)
def test_menu_less_comment_evidence_rejects_incomplete_connections(
    field: str, value: JsonValue
) -> None:
    """Never infer completion from a missing sorter when source work is hidden or unresolved."""
    source = menu_less_story()
    feedback = FacebookData.object(source["feedback"])
    rendering = FacebookData.object(feedback["comment_rendering_instance_for_feed_location"])
    connection = FacebookData.object(rendering["comments"])
    if field.startswith("replies_"):
        edges = connection["edges"]
        assert isinstance(edges, list)
        node = FacebookData.object(FacebookData.object(edges[0])["node"])
        replies = FacebookData.object(FacebookData.object(node["feedback"])["replies_fields"])
        replies[field.removeprefix("replies_")] = value
    elif field in {"has_next_page", "has_previous_page"}:
        FacebookData.object(connection["page_info"])[field] = value
    elif field in {"geoblocked_comment_tombstones", "intent_selection_footer_string"}:
        rendering[field] = value
    else:
        connection[field] = value
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(source)
    assert not data.terminal_comments("10")


def test_menu_less_comment_evidence_is_scoped_and_invalidated_by_new_work() -> None:
    """Account for supplied identities despite stale summaries and reject contradictory updates."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(menu_less_story())
    assert data.terminal_comments("10")
    assert not data.terminal_comments("20")
    assert [(item.id, item.kind) for item in data.thread("10")] == [
        ("10", "post"),
        ("100", "comment"),
    ]
    data.consume({"id": "feedback:20", "comment_rendering_instance_for_feed_location": {}})
    assert data.terminal_comments("10")
    data.consume({"id": "feedback:10", "comments": [comment("101")]})
    assert not data.terminal_comments("10")
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(menu_less_story())
    data.consume({"id": "feedback:10", "comment_rendering_instance_for_feed_location": {}})
    assert not data.terminal_comments("10")


def test_scoped_stories_and_direct_reply_parents() -> None:
    """Collect only the target's own posts and preserve reply-to-reply relationships."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    source = story()
    source["attached_story"] = story("99")
    data.consume(
        {"require": [[{"data": {"node": source}}, {"data": {"node": story("12", "456")}}]]}
    )
    assert set(data.posts) == {"10"}
    items = data.thread("10")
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
    assert by_id["22"].parent is not None and by_id["22"].parent.key == ("comment", "21")
    assert by_id["22"].parent.kind == "reply"
    assert by_id["20"].payload["author"] == {
        "name": "Fixture author",
        "url": "https://www.facebook.com/profile.php?id=42",
    }


@pytest.mark.parametrize(
    ("attachment", "shared", "expected"),
    [
        ({"media": {"__typename": "Photo"}}, False, "image post"),
        ({"styles": {"attachment": {"media": {"__typename": "Photo"}}}}, False, "image post"),
        ({"media": {"__typename": "Photo"}}, True, "shared post with image"),
        ({"media": {"__typename": "GenericAttachmentMedia"}}, False, "attachment-only post"),
        ({"media": {"__typename": "Video"}}, False, "attachment-only post"),
        ({}, True, "shared post"),
    ],
)
def test_textless_posts_describe_verified_attachments_without_borrowing_text(
    attachment: JsonObject, shared: bool, expected: str
) -> None:
    """Describe photos and shares from scoped metadata while preserving actual text and identities."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    node: JsonObject = {"post_id": "10", "target_group": {"id": "123"}, "message": None}
    media: JsonObject = {"attachments": [attachment]}
    if shared:
        media.update({"post_id": "99", "message": {"text": "Quoted text is not the post body"}})
        node["attached_story"] = media
    else:
        node.update(media)
    data.consume(node)
    item = data.thread("10")[0]
    assert item.payload["content"] == f"[AUDRE: {expected}; no accompanying text]"
    assert set(data.posts) == {"10"}
    data.consume({"post_id": "10", "message": {"text": "Actual caption"}})
    assert data.thread("10")[0].payload["content"] == "Actual caption"


def test_missing_or_unclassified_post_content_is_not_inferred_from_an_image() -> None:
    """An avatar is not a post photo, and an attachment does not prove absent source text."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(
        {
            "post_id": "10",
            "target_group": {"id": "123"},
            "message": None,
            "actors": [{"profile_picture": {"__typename": "Photo"}}],
        }
    )
    assert data.thread("10")[0].payload["content"] is None
    data.consume(
        {
            "post_id": "11",
            "target_group": {"id": "123"},
            "attachments": [{"media": {"__typename": "Photo"}}],
        }
    )
    with pytest.raises(AudreError, match="text structure"):
        data.thread("11")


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
    with pytest.raises(AudreError, match="unresolved ancestry"):
        data.thread("10")
    data.consume({"post_id": "10", "comments": [comment("999")]})
    items = data.thread("10")
    by_id = {item.id: item for item in items}
    assert set(by_id) == {"10", "20", "21", "22", "23", "24", "999"}
    assert by_id["23"].parent is not None and by_id["23"].parent.id == "999"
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
        data.thread("10")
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


def test_complete_facebook_thread_preserves_deep_ancestry_and_rejects_partial_context() -> None:
    """Every accessible observed reply is required, and an unresolved parent fails completion."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    source = story()
    source["comet_sections"] = {
        "content": {
            "story": {"post_id": "10", "target_group": {"id": "123"}, "message": {"text": "root"}}
        }
    }
    source["comments"] = [
        comment(str(100 + index), str(99 + index) if index else None, index) for index in range(80)
    ]
    data.consume(source)
    items = data.thread("10")
    assert len(items) == 81
    assert items[-1].root is not None and items[-1].root.id == "10"
    assert items[-1].parent is not None and items[-1].parent.id == "178"
    data.consume({"post_id": "10", "comments": [comment("999", "888", 1)]})
    with pytest.raises(AudreError, match="unresolved ancestry"):
        data.thread("10")
    data.consume({"post_id": "10", "comments": [comment("888")]})
    assert len(data.thread("10")) == 83
    with pytest.raises(AudreError, match="conflicting parent"):
        data.consume({"post_id": "10", "comments": [comment("999", "100", 1)]})


def test_facebook_discussion_links_reject_credentialed_and_nonstandard_origins() -> None:
    """Source-provided links must keep the discussion on the normal authenticated origin."""
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    for url in (
        "https://name:password@www.facebook.com/groups/123/posts/10/",
        "https://www.facebook.com:444/groups/123/posts/10/",
        "https://www.facebook.com:bad/groups/123/posts/10/",
    ):
        assert target.post_id(url) is None


def test_comment_totals_remain_post_scoped_and_cannot_hide_observed_activity() -> None:
    """Zero proof must belong to the active post and cannot erase a positive total in the same read."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    first, other = story(), story("20")
    first["comet_sections"], other["comet_sections"] = {}, {}
    first["feedback"] = {
        "id": "feedback:10",
        "comment_rendering_instance": {"comments": {"total_count": 0}},
    }
    other["feedback"] = {
        "id": "feedback:20",
        "comment_rendering_instance": {"comments": {"total_count": 7}},
    }
    first["attached_story"] = {"comment_rendering_instance": {"comments": {"total_count": 50}}}
    data.consume([first, other])
    assert data.comment_totals == {"10": 0, "20": 7}
    for total in (3, 0, True, -1):
        data.consume(
            {
                "id": "feedback:10",
                "comment_rendering_instance_for_feed_location": {
                    "comments": {"total_count": total}
                },
            }
        )
    assert data.comment_totals == {"10": 3, "20": 7}
