"""Validate Facebook's scoped streamed feed ordering independently of network and persistence."""

from __future__ import annotations

from datetime import UTC, datetime
import json

import pytest

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError
from audre.sites.facebook_data import FacebookTarget
from audre.sites.facebook_feeds import FacebookFeedData, FacebookFeedMode


class FacebookFeedPackets:
    """Build the indexed stream and deferred pagination shapes observed in the browser."""

    @staticmethod
    def header(mode: FacebookFeedMode = "CHRONOLOGICAL") -> JsonObject:
        """Supply source-selected mode and group identity rather than an echoed query parameter."""
        return {
            "__typename": "GroupsSectionHeaderUnit",
            "title": {"text": FacebookFeedData.mode_labels[mode]},
            "target_group": {"id": "123"},
        }

    @staticmethod
    def story(identifier: str, time: int = 1795860000) -> JsonObject:
        """Return an in-scope story with exact creation time and observed content."""
        return {
            "__typename": "Story",
            "post_id": identifier,
            "creation_time": time,
            "permalink_url": f"https://www.facebook.com/groups/123/posts/{identifier}/",
            "message": {"text": f"Content {identifier}"},
            "feedback": {"id": f"feedback:{identifier}", "total_comment_count": 2},
        }

    @staticmethod
    def base(node: JsonObject, *, group: str = "123") -> JsonObject:
        """Start one source page; later stream packets supply its remaining positions."""
        return {"data": {"node": {"id": group, "group_feed": {"edges": [{"node": node}]}}}}

    @staticmethod
    def edge(index: int, node: JsonObject) -> JsonObject:
        """Use an explicit source position so arrival order cannot reorder the displayed feed."""
        return {"path": ["node", "group_feed", "edges", index], "data": {"node": node}}

    @staticmethod
    def info(cursor: str | None = "next", has_next: bool = True) -> JsonObject:
        """Associate pagination only with the active group feed, never profile/comment pages."""
        return {
            "path": ["node", "group_feed"],
            "data": {"page_info": {"end_cursor": cursor, "has_next_page": has_next}},
        }

    @staticmethod
    def video_entity() -> JsonObject:
        """Defer player configuration for a video entity referenced by the story text."""
        return {
            "path": [
                "node",
                "group_feed",
                "edges",
                1,
                "node",
                "comet_sections",
                "content",
                "story",
                "comet_sections",
                "message",
                "story",
                "message",
                "ranges",
                0,
                "entity",
            ],
            "label": "VideoPlayerRelay_video$defer$InstreamVideoAdBreaksPlayer_video",
            "data": {
                "id": "video:999",
                "instream_extra_config": {"instream_halo_delay_time_seconds": 19},
                "instream_video_ad_breaks_comet": None,
            },
        }


def test_facebook_feed_accepts_configured_vanity_links_after_group_resolution() -> None:
    """Numeric group metadata and configured vanity permalinks describe the same feed."""
    packets = FacebookFeedPackets()
    target = FacebookTarget("https://www.facebook.com/groups/example/")
    feed = FacebookFeedData(target, "CHRONOLOGICAL")
    story = packets.story("10")
    story["permalink_url"] = "https://www.facebook.com/groups/example/posts/10/"
    feed.ingest(
        json.dumps(
            {
                "data": {
                    "group": {
                        "__typename": "Group",
                        "id": "123",
                        "url": target.url,
                        "vanity": "example",
                        "group_feed": {
                            "edges": [
                                {"node": packets.header()},
                                {"node": story},
                                {"node": packets.story("20")},
                            ],
                            "page_info": {"has_next_page": False, "end_cursor": None},
                        },
                    }
                }
            }
        )
    )
    batch = feed.completed.popleft()
    assert target.identifier == "123"
    assert [entry.source_identity for entry in batch.entries] == ["10", "20"]
    assert batch.signals["10"]["content"] == "Content 10"
    assert batch.signals["20"]["content"] == "Content 20"
    assert target.post_id("https://www.facebook.com/groups/unrelated/posts/10/") is None
    assert target.post_id("https://unrelated.example/groups/example/posts/10/") is None


def test_facebook_feed_preserves_indexed_order_and_ignores_unrelated_pagination() -> None:
    """SSR wrappers and continuation responses share one scoped ordered-page contract."""
    packets = FacebookFeedPackets()
    feed = FacebookFeedData(FacebookTarget("https://www.facebook.com/groups/123/"), "CHRONOLOGICAL")
    feed.ingest(json.dumps({"require": [{"__bbox": {"result": packets.base(packets.header())}}]}))
    feed.ingest(
        "\n".join(
            json.dumps(packet)
            for packet in [
                packets.edge(2, packets.story("20", 1795850000)),
                packets.edge(1, packets.story("10")),
                packets.video_entity(),
                {"data": {"node": {"profiles": {"page_info": {"has_next_page": False}}}}},
                {
                    "path": ["node", "group_feed", "edges", 2, "node", "attachments", 0, "media"],
                    "data": {"dubbed_track_mapping": None},
                },
                {
                    "path": [
                        "node",
                        "group_feed",
                        "edges",
                        2,
                        "node",
                        "comet_sections",
                        "content",
                        "story",
                        "attachments",
                        0,
                        "styles",
                        "attachment",
                        "style_infos",
                        0,
                        "fb_shorts_story",
                    ],
                    "data": {"comet_bf_affiliate_link_data": None},
                },
                packets.info(),
                packets.video_entity(),
                {
                    "path": [
                        "node",
                        "group_feed",
                        "edges",
                        2,
                        "node",
                        "comet_sections",
                        "content",
                        "story",
                        "comet_sections",
                        "attached_story",
                        "story",
                        "attached_story",
                        "comet_sections",
                        "attached_story_layout",
                        "story",
                        "attachments",
                        0,
                        "styles",
                        "attachment",
                        "all_subattachments",
                        "nodes",
                        1,
                        "media",
                        "video_grid_renderer",
                        "video",
                    ],
                    "data": {
                        "id": "video:999",
                        "instream_extra_config": None,
                        "instream_video_ad_breaks_comet": [],
                    },
                },
                {
                    "path": [
                        "node",
                        "group_feed",
                        "edges",
                        2,
                        "node",
                        "attachments",
                        0,
                        "styles",
                        "attachment",
                        "style_infos",
                        0,
                        "fb_shorts_story",
                    ],
                    "data": {
                        "post_id": "999",
                        "url": "https://www.facebook.com/reel/999/",
                        "message": {"text": "Nested attachment metadata"},
                    },
                },
            ]
        )
    )
    batch = feed.completed.popleft()
    assert [entry.source_identity for entry in batch.entries] == ["10", "20"]
    assert batch.entries[0].created_at == datetime.fromtimestamp(1795860000, UTC)
    assert batch.has_next_page and batch.cursor == "next"
    assert batch.signals["10"]["content"] == "Content 10"
    assert batch.signals["10"]["comment_count"] == 2
    assert "999" not in feed.data.posts
    feed.ingest(
        "\n".join(
            json.dumps(packet)
            for packet in [
                packets.base(packets.header()),
                packets.edge(1, packets.story("10")),
                packets.edge(2, packets.story("20", 1795850000)),
                packets.info(),
            ]
        )
    )
    assert not feed.completed
    feed.ingest(
        "\n".join(
            json.dumps(packet)
            for packet in [
                packets.base(packets.story("30")),
                packets.edge(1, packets.story("40")),
                packets.info("later"),
            ]
        )
    )
    assert [entry.source_identity for entry in feed.completed.popleft().entries] == ["30", "40"]


@pytest.mark.parametrize(
    "case, message",
    [
        ("foreign", "another group"),
        ("mode", "sorting mode"),
        ("missing", "missing an indexed"),
        ("conflict", "contradictory source edges"),
        ("unknown", "not a recognized discussion"),
        ("foreign-story", "outside its verified group"),
        ("unscoped", "verified group scope"),
        ("cursor", "source cursor"),
        ("unknown-fragment", "continuation shape"),
        ("invalid-media-position", "continuation shape"),
        ("invalid-entity-position", "continuation shape"),
        ("invalid-entity-edge", "continuation shape"),
        ("unknown-entity-defer", "continuation shape"),
        ("unscoped-entity", "verified group scope"),
    ],
)
def test_facebook_feed_refuses_ambiguous_scope_sort_order_and_pagination(
    case: str, message: str
) -> None:
    """No malformed or unrelated source can establish a completed required feed page."""
    packets = FacebookFeedPackets()
    feed = FacebookFeedData(FacebookTarget("https://www.facebook.com/groups/123/"), "CHRONOLOGICAL")
    with pytest.raises(AudreError, match=message):
        if case == "unscoped-entity":
            feed.ingest(json.dumps(packets.video_entity()))
        if case == "unscoped":
            feed.ingest(json.dumps(packets.edge(0, packets.story("10"))))
        feed.ingest(
            json.dumps(
                packets.base(
                    packets.header("RECENT_ACTIVITY" if case == "mode" else "CHRONOLOGICAL"),
                    group="999" if case == "foreign" else "123",
                )
            )
        )
        story = packets.story("10")
        if case == "foreign-story":
            story["permalink_url"] = "https://www.facebook.com/groups/999/posts/10/"
        if case == "unknown":
            story["__typename"] = "UnrecognizedFeedUnit"
        feed.ingest(json.dumps(packets.edge(2 if case == "missing" else 1, story)))
        if case == "conflict":
            feed.ingest(json.dumps(packets.edge(1, packets.story("20"))))
        if case == "unknown-fragment":
            feed.ingest(json.dumps({"path": ["node", "group_feed", "unknown"], "data": {}}))
        if case in {"invalid-entity-position", "invalid-entity-edge", "unknown-entity-defer"}:
            entity = packets.video_entity()
            path = entity["path"]
            assert isinstance(path, list)
            if case == "invalid-entity-position":
                path[-2] = True
            elif case == "invalid-entity-edge":
                path[3] = -1
            else:
                entity["label"] = "UnknownDeferredEntity"
            feed.ingest(json.dumps(entity))
        if case == "invalid-media-position":
            feed.ingest(
                json.dumps(
                    {
                        "path": [
                            "node",
                            "group_feed",
                            "edges",
                            True,
                            "node",
                            "attachments",
                            0,
                            "media",
                        ],
                        "data": {"page_info": {"has_next_page": False}},
                    }
                )
            )
        feed.ingest(json.dumps(packets.info(None if case == "cursor" else "next")))
    assert not feed.completed
