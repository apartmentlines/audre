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


def paginated_story() -> JsonObject:
    """Expose one supplied top-level comment and an explicit unfiltered next page."""
    source = menu_less_story()
    feedback = FacebookData.object(source["feedback"])
    feedback["comment_rendering_instance"] = {"comments": {"total_count": 2}}
    rendering = FacebookData.object(feedback["comment_rendering_instance_for_feed_location"])
    rendering["selected_intent"] = {"intent_token": "CHRONOLOGICAL_UNFILTERED_INTENT_V1"}
    connection = FacebookData.object(rendering["comments"])
    connection.update(
        count=1, total_count=2, page_info={"has_next_page": True, "has_previous_page": False}
    )
    return source


def menu_less_reply_story(depth: int = 2) -> JsonObject:
    """Supply the observed menu-less connection with a complete nested reply tree."""
    source = menu_less_story()
    feedback = FacebookData.object(source["feedback"])
    rendering = FacebookData.object(feedback["comment_rendering_instance_for_feed_location"])
    edges = FacebookData.object(rendering["comments"])["edges"]
    assert isinstance(edges, list)
    node = FacebookData.object(FacebookData.object(edges[0])["node"])
    for level in range(depth + 1):
        children: list[JsonValue] = []
        fields: JsonObject = {
            "count": int(level < depth),
            "total_count": int(level < depth),
            "has_only_low_quality_comments": False,
        }
        if level < depth:
            fields["filtering_footer_string"] = ""
            child = comment(str(101 + level), str(100 + level), level + 1)
            children.append({"node": child})
        node["feedback"] = {
            "replies_fields": fields,
            "replies_connection": {
                "edges": children,
                "page_info": {"has_next_page": False, "has_previous_page": False},
            },
        }
        if children:
            node = FacebookData.object(FacebookData.object(children[0])["node"])
    return source


def test_menu_less_reply_tree_preserves_deep_immediate_parents() -> None:
    """Finish fully supplied replies without dropping them or requiring an absent sorter."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(menu_less_reply_story(10))
    assert data.terminal_comments("10")
    items = data.thread("10")
    assert len(items) == 12
    assert items[-1].id == "110"
    assert items[-1].parent is not None and items[-1].parent.id == "109"


@pytest.mark.parametrize("level", [0, 1])
@pytest.mark.parametrize(
    "field,value",
    [
        ("has_next_page", True),
        ("has_previous_page", True),
        ("page_info", {}),
        ("edges", []),
        ("count", 2),
        ("total_count", 2),
        ("filtering_footer_string", "Hidden replies"),
        ("has_only_low_quality_comments", True),
        ("has_only_low_quality_comments", None),
        ("parent", {"id": "opaque:999"}),
        ("parent", None),
    ],
)
def test_menu_less_reply_tree_rejects_incomplete_or_conflicting_proof(
    field: str, value: JsonValue, level: int
) -> None:
    """Require every reply, immediate parent and terminal page without hidden work."""
    source = menu_less_reply_story()
    feedback = FacebookData.object(source["feedback"])
    rendering = FacebookData.object(feedback["comment_rendering_instance_for_feed_location"])
    edges = FacebookData.object(rendering["comments"])["edges"]
    assert isinstance(edges, list)
    root = FacebookData.object(FacebookData.object(edges[0])["node"])
    if level:
        replies = FacebookData.object(FacebookData.object(root["feedback"])["replies_connection"])
        children = replies["edges"]
        assert isinstance(children, list)
        root = FacebookData.object(FacebookData.object(children[0])["node"])
    reply_feedback = FacebookData.object(root["feedback"])
    connection = FacebookData.object(reply_feedback["replies_connection"])
    if field in {"has_next_page", "has_previous_page"}:
        FacebookData.object(connection["page_info"])[field] = value
    elif field in {"page_info", "edges"}:
        connection[field] = value
    elif field == "parent":
        replies = connection["edges"]
        assert isinstance(replies, list)
        FacebookData.object(FacebookData.object(replies[0])["node"])[
            "comment_direct_parent"
        ] = value
    else:
        FacebookData.object(reply_feedback["replies_fields"])[field] = value
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(source)
    assert not data.terminal_comments("10")


def final_comment_page() -> JsonObject:
    """Supply a terminal continuation without repeating its initial selection metadata."""
    return {
        "id": "feedback:10",
        "comment_rendering_instance_for_feed_location": {
            "comments": {
                "edges": [{"node": comment("101")}],
                "page_info": {"has_next_page": False, "has_previous_page": True},
            }
        },
    }


@pytest.mark.parametrize(
    "token", ["CHRONOLOGICAL_UNFILTERED_INTENT_V1", "RANKED_UNFILTERED_INTENT_V1"]
)
def test_comment_pagination_requires_a_terminal_unfiltered_continuation(token: str) -> None:
    """Keep source-confirmed work pending until the inclusive connection closes."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    source = paginated_story()
    rendering = FacebookData.object(
        FacebookData.object(source["feedback"])["comment_rendering_instance_for_feed_location"]
    )
    rendering["selected_intent"] = {"intent_token": token}
    data.consume(source)
    assert data.pending_comment_pages == {"10"}
    data.consume(final_comment_page())
    assert not data.pending_comment_pages
    assert [item.id for item in data.thread("10")] == ["10", "100", "101"]
    data.consume(source)
    assert data.pending_comment_pages == {"10"}


@pytest.mark.parametrize(
    "page",
    [
        None,
        {},
        {"has_next_page": 0, "has_previous_page": True},
        {"has_next_page": False},
        {"has_next_page": False, "has_previous_page": 0},
    ],
)
def test_comment_pagination_does_not_close_on_incomplete_page_metadata(page: JsonValue) -> None:
    """Missing or malformed flags cannot revoke an observed next page."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(paginated_story())
    packet = final_comment_page()
    rendering = FacebookData.object(packet["comment_rendering_instance_for_feed_location"])
    FacebookData.object(rendering["comments"])["page_info"] = page
    data.consume(packet)
    assert data.pending_comment_pages == {"10"}


def test_filtered_comment_pagination_cannot_close_inclusive_work() -> None:
    """Switching to filtered or unknown source intent cannot prove complete coverage."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(paginated_story())
    packet = final_comment_page()
    rendering = FacebookData.object(packet["comment_rendering_instance_for_feed_location"])
    rendering["selected_intent"] = {"intent_token": "RANKED_FILTERED_INTENT_V1"}
    data.consume(packet)
    assert data.pending_comment_pages == {"10"}
    data.consume(final_comment_page())
    assert data.pending_comment_pages == {"10"}
    data.consume(paginated_story())
    data.consume(final_comment_page())
    assert not data.pending_comment_pages


@pytest.mark.parametrize("token", [None, {}, [], True, "UNKNOWN"])
def test_malformed_comment_intent_cannot_close_pending_pages(token: JsonValue) -> None:
    """Reject malformed mode evidence without interpreting or hashing arbitrary source values."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(paginated_story())
    packet = final_comment_page()
    FacebookData.object(packet["comment_rendering_instance_for_feed_location"])[
        "selected_intent"
    ] = {"intent_token": token}
    data.consume(packet)
    assert data.pending_comment_pages == {"10"}


def test_comment_pagination_is_scoped_to_its_feedback_post() -> None:
    """A different discussion cannot close the selected post's pending page."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(paginated_story())
    data.consume(story("30"))
    packet = final_comment_page()
    packet["id"] = "feedback:30"
    data.consume(packet)
    assert data.pending_comment_pages == {"10"}


def inclusive_empty_story() -> JsonObject:
    """Supply complete unfiltered zero-comment evidence without a sort control."""
    source = menu_less_story()
    feedback = FacebookData.object(source["feedback"])
    feedback["can_viewer_comment"] = False
    feedback["have_comments_been_disabled"] = True
    rendering = FacebookData.object(feedback["comment_rendering_instance_for_feed_location"])
    rendering["selected_intent"] = {
        "title": "All comments",
        "intent_token": "CHRONOLOGICAL_UNFILTERED_INTENT_V1",
    }
    FacebookData.object(rendering["comments"])["edges"] = []
    return source


def disabled_notice_story() -> JsonObject:
    """Expose scoped disabled-comment proof alongside an empty filtered connection."""
    source = inclusive_empty_story()
    feedback = FacebookData.object(source["feedback"])
    feedback["comments_disabled_notice_renderer"] = {
        "notice_message": {"text": "Request to participate submitted for Fixture group"}
    }
    rendering = FacebookData.object(feedback["comment_rendering_instance_for_feed_location"])
    rendering["selected_intent"] = {
        "title": "Most relevant",
        "intent_token": "RANKED_FILTERED_INTENT_V1",
    }
    return source


def test_disabled_comment_notice_is_scoped_and_does_not_complete_filtered_connections() -> None:
    """Retain an independent empty-discussion proof without accepting a filtered connection."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(disabled_notice_story())
    assert data.disabled_comment_notices == {
        "10": "Request to participate submitted for Fixture group"
    }
    assert not data.terminal_comments("10")
    assert not data.terminal_comments("20")


@pytest.mark.parametrize(
    "field,value",
    [
        ("have_comments_been_disabled", False),
        ("can_viewer_comment", True),
        ("comments_disabled_notice_renderer", None),
        ("overall_total", 1),
        ("overall_total", False),
        ("overall_total", None),
        ("comment_rendering_instance_for_feed_location", {}),
        ("filtering_footer_string", "Some comments are hidden"),
    ],
)
def test_disabled_comment_notice_requires_explicit_consistent_proof(
    field: str, value: JsonValue
) -> None:
    """Do not manufacture empty coverage from a notice without its matching source proof."""
    source = disabled_notice_story()
    feedback = FacebookData.object(source["feedback"])
    if field == "overall_total":
        comments = FacebookData.object(
            FacebookData.object(feedback["comment_rendering_instance"])["comments"]
        )
        comments["total_count"] = value
    elif field == "filtering_footer_string":
        rendering = FacebookData.object(feedback["comment_rendering_instance_for_feed_location"])
        FacebookData.object(rendering["comments"])[field] = value
    else:
        feedback[field] = value
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(source)
    assert not data.disabled_comment_notices
    assert not data.terminal_comments("10")


def test_disabled_comment_notice_is_revoked_by_contradictory_source_updates() -> None:
    """Revoke stale disabled-comment proof when capability, notice or coverage changes."""
    updates: tuple[JsonObject, ...] = (
        {"have_comments_been_disabled": False},
        {"can_viewer_comment": True},
        {"comments_disabled_notice_renderer": None},
        {"comment_rendering_instance_for_feed_location": {}},
        {"comment_rendering_instance": {"comments": {"total_count": 1}}},
    )
    for update in updates:
        data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
        data.consume(disabled_notice_story())
        assert "10" in data.disabled_comment_notices
        data.consume({"id": "feedback:10", **update})
        assert not data.disabled_comment_notices


def test_inclusive_empty_connection_proves_terminal_comment_coverage() -> None:
    """Accept explicit complete empty source data without inventing a comment."""
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(inclusive_empty_story())
    assert data.terminal_comments("10")
    assert not data.terminal_comments("20")
    assert [(item.id, item.kind) for item in data.thread("10")] == [("10", "post")]


@pytest.mark.parametrize(
    "field,value",
    [
        ("selected_intent", {"title": "All comments"}),
        ("selected_intent", {"intent_token": "RANKED_UNFILTERED_INTENT_V1"}),
        ("selected_intent", None),
        ("has_next_page", True),
        ("has_previous_page", True),
        ("page_info", {}),
        ("filtering_footer_string", "Some comments are hidden"),
        ("geoblocked_comment_tombstones", [{}]),
        ("intent_selection_footer_string", "Some comments are unavailable"),
        ("total_count", 1),
        ("count", None),
        ("edges", None),
    ],
)
def test_inclusive_empty_connection_rejects_missing_or_conflicting_proof(
    field: str, value: JsonValue
) -> None:
    """Empty edges cannot finish filtered, paginated, hidden or incomplete source work."""
    source = inclusive_empty_story()
    feedback = FacebookData.object(source["feedback"])
    rendering = FacebookData.object(feedback["comment_rendering_instance_for_feed_location"])
    connection = FacebookData.object(rendering["comments"])
    if field in {
        "selected_intent",
        "geoblocked_comment_tombstones",
        "intent_selection_footer_string",
    }:
        rendering[field] = value
    elif field in {"has_next_page", "has_previous_page"}:
        FacebookData.object(connection["page_info"])[field] = value
    else:
        connection[field] = value
    data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    data.consume(source)
    assert not data.terminal_comments("10")


def test_inclusive_empty_connection_is_invalidated_by_new_source_work() -> None:
    """Later comments, larger totals or incomplete connections revoke empty coverage."""
    updates: tuple[JsonObject, ...] = (
        {"comments": [comment("101")]},
        {"comment_rendering_instance": {"comments": {"total_count": 1}}},
        {"comment_rendering_instance_for_feed_location": {}},
    )
    for update in updates:
        data = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
        data.consume(inclusive_empty_story())
        assert data.terminal_comments("10")
        data.consume({"id": "feedback:10", **update})
        assert not data.terminal_comments("10")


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
