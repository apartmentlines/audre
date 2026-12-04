"""Validate ordered Facebook group-feed packets delivered by ordinary browser actions."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
import json
from typing import Literal

from pydantic import Field, JsonValue

from audre.domain.contracts import Contract, JsonObject
from audre.domain.errors import AudreError
from audre.sites.facebook_data import FacebookData, FacebookTarget
from audre.sites.traversal import FeedEntry

type FacebookFeedMode = Literal["CHRONOLOGICAL", "RECENT_ACTIVITY"]


class FacebookFeedBatch(Contract):
    """Retain one complete ordered page, including explicit pagination and source-change signals."""

    entries: list[FeedEntry] = Field(default_factory=list)
    cursor: str | None = None
    has_next_page: bool
    signals: dict[str, JsonObject] = Field(default_factory=dict)


class FacebookFeedData:
    """Associate streamed edges and deferred pagination with exactly one selected group feed."""

    mode_labels: dict[str, str] = {
        "CHRONOLOGICAL": "new posts",
        "RECENT_ACTIVITY": "recent activity",
    }

    def __init__(self, target: FacebookTarget, mode: FacebookFeedMode) -> None:
        self.target: FacebookTarget = target
        self.mode: FacebookFeedMode = mode
        self.data: FacebookData = FacebookData(target)
        self.mode_verified: bool = False
        self.group_verified: bool = False
        self.pending: dict[int, JsonObject] | None = None
        self.completed: deque[FacebookFeedBatch] = deque()
        self.last: FacebookFeedBatch | None = None
        self.pages: dict[tuple[str | None, bool], FacebookFeedBatch] = {}

    @staticmethod
    def results(value: JsonValue) -> Iterator[JsonObject]:
        """Find source packets in ordered script wrappers without treating nested story data as packets."""
        pending: list[tuple[JsonValue, int]] = [(value, 0)]
        count = 0
        while pending:
            node, depth = pending.pop()
            count += 1
            if count > 200_000 or depth > 150:
                raise AudreError("Facebook feed wrappers exceed the parsing budget")
            if isinstance(node, dict):
                result = FacebookData.object(node.get("__bbox")).get("result")
                if isinstance(result, dict):
                    yield result
                    continue
                if "data" in node and (
                    "path" in node
                    or "errors" in node
                    or "extensions" in node
                    or any(key in FacebookData.object(node["data"]) for key in ("group", "node"))
                ):
                    yield node
                    continue
                pending.extend(
                    (item, depth + 1)
                    for item in reversed(list(node.values()))
                    if isinstance(item, (dict, list))
                )
            elif isinstance(node, list):
                pending.extend(
                    (item, depth + 1) for item in reversed(node) if isinstance(item, (dict, list))
                )

    def ingest(self, source: str) -> None:
        """Consume bounded JSON or newline-delimited responses without logging source bodies."""
        source = source.strip().removeprefix("for (;;);").strip()
        if len(source) > 16_777_216:
            raise AudreError("Facebook feed response exceeds the parsing budget")
        try:
            packets = [json.loads(source)]
        except json.JSONDecodeError:
            try:
                packets = [json.loads(line) for line in source.splitlines() if line.strip()]
            except json.JSONDecodeError as exc:
                raise AudreError("Facebook feed returned unreadable source data") from exc
        for packet in packets:
            self.data.consume(packet)
            for result in self.results(packet):
                self.apply(result)

    def apply(self, result: JsonObject) -> None:
        """Apply only group-feed connections and explicitly scoped stream/defer paths."""
        self.data.check_errors(result)
        data = FacebookData.object(result.get("data"))
        path = result.get("path")
        if isinstance(path, list) and len(path) >= 2 and path[1] == "group_feed":
            if path[0] not in {"group", "node"} or not self.group_verified:
                raise AudreError("Facebook feed continuation lacks verified group scope")
            if (
                len(path) == 4
                and path[2] == "edges"
                and isinstance(path[3], int)
                and not isinstance(path[3], bool)
            ):
                self.edge(path[3], data)
            elif len(path) == 2 and "page_info" in data:
                self.finish(FacebookData.object(data["page_info"]))
            elif self.attachment_metadata(path) or self.video_entity_metadata(
                path, result.get("label")
            ):
                return
            else:
                raise AudreError("Facebook group-feed continuation shape was not recognized")
            return
        for key in ("group", "node"):
            group = FacebookData.object(data.get(key))
            if "group_feed" not in group:
                continue
            identifier = group.get("id")
            if identifier != self.target.identifier:
                if not isinstance(identifier, str) or group.get("vanity") != self.target.identifier:
                    raise AudreError("Facebook feed returned another group")
                self.target.identifier = identifier
            self.group_verified = True
            if self.pending is not None:
                raise AudreError(
                    "Facebook feed started another page before completing its source edges"
                )
            feed = FacebookData.object(group["group_feed"])
            edges = feed.get("edges")
            if not isinstance(edges, list):
                raise AudreError("Facebook group feed lacks an ordered edge array")
            self.pending = {}
            for index, edge in enumerate(edges):
                self.edge(index, FacebookData.object(edge))
            if "page_info" in feed:
                self.finish(FacebookData.object(feed["page_info"]))

    @staticmethod
    def video_entity_metadata(path: list[JsonValue], label: JsonValue) -> bool:
        """Recognize deferred player metadata for a video referenced in story text."""
        return (
            label == "VideoPlayerRelay_video$defer$InstreamVideoAdBreaksPlayer_video"
            and len(path) >= 9
            and path[2] == "edges"
            and isinstance(path[3], int)
            and not isinstance(path[3], bool)
            and 0 <= path[3] <= 200_000
            and path[4] == "node"
            and path[-4:-2] == ["message", "ranges"]
            and isinstance(path[-2], int)
            and not isinstance(path[-2], bool)
            and 0 <= path[-2] <= 200_000
            and path[-1] == "entity"
        )

    @staticmethod
    def attachment_metadata(path: list[JsonValue]) -> bool:
        """Recognize deferred media subtrees without giving them feed-order or completion authority."""
        if (
            len(path) < 8
            or path[2] != "edges"
            or not isinstance(path[3], int)
            or isinstance(path[3], bool)
            or not 0 <= path[3] <= 200_000
            or path[4] != "node"
            or "attachments" not in path[5:]
        ):
            return False
        start = path.index("attachments", 5)
        index = path[start + 1] if start + 1 < len(path) else None
        return (
            isinstance(index, int)
            and not isinstance(index, bool)
            and index >= 0
            and any(part in ("media", "fb_shorts_story") for part in path[start + 2 :])
        )

    def edge(self, index: int, edge: JsonObject) -> None:
        """Retain source positions even when stream fragments arrive out of order."""
        if self.pending is None or index < 0 or index > 200_000:
            raise AudreError("Facebook feed edge has no bounded active source page")
        node = FacebookData.object(edge.get("node"))
        if not node:
            raise AudreError("Facebook feed edge lacks a recognized source node")
        previous = self.pending.get(index)
        if previous is not None and previous != node:
            raise AudreError("Facebook feed has contradictory source edges at one position")
        self.pending[index] = node

    def header(self, node: JsonObject) -> None:
        """Require the returned section label and group identity, independently of the URL parameter."""
        group = FacebookData.object(node.get("target_group"))
        title = FacebookData.object(node.get("title")).get("text")
        if group.get("id") != self.target.identifier or not isinstance(title, str):
            raise AudreError("Facebook feed section lacks verified group/mode evidence")
        if title.strip().lower() != self.mode_labels[self.mode]:
            raise AudreError("Required Facebook feed sorting mode was not returned")
        self.mode_verified = True

    def signals(self, identifier: str, node: JsonObject) -> JsonObject:
        """Retain observed content/count signals that can justify revisiting a cross-pass overlap."""
        result: JsonObject = {}
        post = self.data.posts.get(identifier, {})
        if "content" in post:
            result["content"] = post["content"]
        result["comment_ids"] = [
            key for key, value in self.data.comments.items() if value["post"] == identifier
        ]
        counts = [
            value
            for child in FacebookData.objects(node)
            if isinstance((value := child.get("total_comment_count")), int)
            and not isinstance(value, bool)
        ]
        if identifier in self.data.comment_totals:
            counts.append(self.data.comment_totals[identifier])
        if counts:
            result["comment_count"] = max(counts)
        return result

    def finish(self, info: JsonObject) -> None:
        """Accept pagination only after every indexed edge is present and source mode is verified."""
        if self.pending is None:
            raise AudreError("Facebook feed pagination has no active source page")
        has_next, cursor = info.get("has_next_page"), info.get("end_cursor")
        if not isinstance(has_next, bool) or (cursor is not None and not isinstance(cursor, str)):
            raise AudreError("Facebook feed pagination metadata is invalid")
        if has_next and not cursor:
            raise AudreError("Facebook feed continuation lacks its source cursor")
        if set(self.pending) != set(range(len(self.pending))):
            raise AudreError("Facebook feed stream is missing an indexed source edge")
        entries: list[FeedEntry] = []
        signals: dict[str, JsonObject] = {}
        for index in range(len(self.pending)):
            node = self.pending[index]
            if node.get("__typename") == "GroupsSectionHeaderUnit":
                self.header(node)
                continue
            if node.get("__typename") != "Story":
                raise AudreError(
                    "Facebook feed unit is not a recognized discussion or section header"
                )
            identifier, url = node.get("post_id"), node.get("permalink_url")
            if not isinstance(identifier, str) or not isinstance(url, str):
                raise AudreError("Facebook feed story lacks explicit scoped source identity")
            if self.target.post_id(url) != identifier:
                raise AudreError("Facebook feed story is outside its verified group")
            entries.append(
                FeedEntry(
                    source_identity=identifier,
                    created_at=self.data.timestamp(node.get("creation_time")),
                )
            )
            signals[identifier] = self.signals(identifier, node)
        if not self.mode_verified:
            raise AudreError("Required Facebook feed section header was not verified")
        batch = FacebookFeedBatch(
            entries=entries, cursor=cursor, has_next_page=has_next, signals=signals
        )
        key = batch.cursor, batch.has_next_page
        previous = self.pages.get(key)
        if previous is not None:
            if previous.entries != batch.entries:
                raise AudreError(
                    "Facebook feed repeated a pagination cursor with contradictory source positions"
                )
            previous.signals.update(batch.signals)
            self.pending = None
            return
        self.pages[key] = batch
        self.completed.append(batch)
        self.last = batch
        self.pending = None
