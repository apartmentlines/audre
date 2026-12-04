"""Keep unused comment attachment failures separate from required collection evidence."""

from __future__ import annotations

import copy
import json
from typing import cast

import pytest
from pydantic import JsonValue

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError
from audre.sites.facebook_data import FacebookData, FacebookTarget
from audre.sites.facebook_feeds import FacebookFeedData
from .test_facebook_data import story
from .test_facebook_feeds import FacebookFeedPackets


class PartialCommentResponse:
    """Reproduce the observed field exception using synthetic comments and feed positions."""

    def __init__(self, streamed: bool = True, absolute: bool = False) -> None:
        self.story: JsonObject = story()
        path: list[JsonValue] = [
            "node",
            "comet_sections",
            "feedback",
            "story",
            "story_ufi_container",
            "story",
            "feedback_context",
            "interesting_top_level_comments",
            0,
            "comment",
        ]
        self.data: JsonObject = {"node": self.story}
        node: JsonValue = self.data
        for key in path:
            if isinstance(node, dict) and isinstance(key, str):
                node = node[key]
            else:
                assert isinstance(node, list) and isinstance(key, int)
                node = cast(list[JsonValue], node)[key]
        assert isinstance(node, dict)
        self.comment: dict[str, JsonValue] = node
        self.comment["attached_story"] = None
        prefix: list[JsonValue] = ["node", "group_feed", "edges", 1]
        if streamed:
            self.packet: JsonObject = {"path": prefix, "data": self.data}
            error_path = prefix + path if absolute else path
        else:
            self.packet = {
                "data": {
                    "node": {
                        "id": "123",
                        "group_feed": {
                            "edges": [
                                {"node": FacebookFeedPackets.header("RECENT_ACTIVITY")},
                                self.data,
                            ],
                            "page_info": {"end_cursor": "next", "has_next_page": True},
                        },
                    }
                }
            }
            error_path = prefix + path
        self.path: list[JsonValue] = error_path
        self.error: JsonObject = {
            "message": "A server error field_exception occured. Check server logs for details.",
            "severity": "ERROR",
            "path": error_path + ["attached_story"],
        }
        self.packet["errors"] = [self.error]

    def feed(self) -> FacebookFeedData:
        """Start the same verified activity feed for streamed and complete responses."""
        feed = FacebookFeedData(
            FacebookTarget("https://www.facebook.com/groups/123/"), "RECENT_ACTIVITY"
        )
        if "path" in self.packet:
            feed.ingest(
                json.dumps(FacebookFeedPackets.base(FacebookFeedPackets.header("RECENT_ACTIVITY")))
            )
        return feed


@pytest.mark.parametrize(("streamed", "absolute"), [(True, False), (True, True), (False, True)])
def test_unused_comment_attachment_error_preserves_records_and_feed_evidence(
    streamed: bool,
    absolute: bool,
) -> None:
    """A null unused field cannot discard intact text, ancestry, timestamps, or pagination."""
    source = PartialCommentResponse(streamed, absolute)
    baseline = copy.deepcopy(source.packet)
    del baseline["errors"]
    expected = FacebookData(FacebookTarget("https://www.facebook.com/groups/123/"))
    expected.consume(baseline)
    feed = source.feed()
    feed.ingest(json.dumps(source.packet))
    if streamed:
        assert not feed.completed
        feed.ingest(json.dumps(FacebookFeedPackets.info()))
    batch = feed.completed.popleft()
    assert [entry.source_identity for entry in batch.entries] == ["10"]
    assert batch.cursor == "next" and batch.has_next_page
    assert feed.data.thread("10") == expected.thread("10")
    assert [item.id for item in feed.data.thread("10")] == ["10", "20", "21", "22"]


@pytest.mark.parametrize(
    "condition",
    [
        "body",
        "created_time",
        "comment_direct_parent",
        "author",
        "post_attachment",
        "missing_path",
        "bad_path",
        "null_comment",
        "missing_attachment",
        "non_null_attachment",
        "mixed_errors",
        "missing_body",
        "missing_identity",
        "bad_index",
        "missing_data",
    ],
)
def test_source_errors_still_reject_required_or_unverifiable_data(condition: str) -> None:
    """Tolerance requires a resolved intact comment and covers no other source failure."""
    source = PartialCommentResponse()
    if condition in {"body", "created_time", "comment_direct_parent", "author"}:
        source.error["path"] = source.path + [condition]
    elif condition == "post_attachment":
        source.story["attached_story"] = None
        source.error["path"] = ["node", "attached_story"]
    elif condition == "missing_path":
        del source.error["path"]
    elif condition == "bad_path":
        source.error["path"] = "comment.attached_story"
    elif condition == "null_comment":
        source.comment.clear()
    elif condition == "missing_attachment":
        del source.comment["attached_story"]
    elif condition == "non_null_attachment":
        attachment: JsonObject = {"post_id": "99"}
        source.comment["attached_story"] = attachment
    elif condition == "mixed_errors":
        source.packet["errors"] = [source.error, {"message": "Required source failed"}]
    elif condition == "missing_body":
        del source.comment["body"]
    elif condition == "missing_identity":
        del source.comment["legacy_fbid"]
    elif condition == "bad_index":
        source.error["path"] = source.path[:-2] + [True, "comment", "attached_story"]
    elif condition == "missing_data":
        source.packet["data"] = None
    with pytest.raises(AudreError, match="response reported an error"):
        source.feed().ingest(json.dumps(source.packet))
