"""Read observed Facebook story/comment fields without retaining transport metadata."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from pydantic import JsonValue

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, ConfigurationError
from audre.sites.collection import SourceItem, SourceReference


class FacebookTarget:
    """Canonicalize group and post locations without copying tracking query parameters."""

    hosts: set[str] = {"facebook.com", "www.facebook.com", "m.facebook.com"}

    def __init__(self, url: str) -> None:
        location = urlsplit(url)
        match = re.fullmatch(r"/groups/([A-Za-z0-9_.-]+)/?", location.path)
        if (
            location.scheme != "https"
            or location.hostname not in self.hosts
            or location.username is not None
            or location.password is not None
            or location.port not in {None, 443}
            or match is None
        ):
            raise ConfigurationError("Facebook target must be an HTTPS group URL")
        self.identifier: str = match.group(1)
        self.configured_identifier: str = self.identifier

    @property
    def url(self) -> str:
        """Use one target representation for entity identity and source provenance."""
        return f"https://www.facebook.com/groups/{self.identifier}/"

    def post_id(self, url: str) -> str | None:
        """Accept the configured group name and its verified numeric identity."""
        location = urlsplit(url)
        group = f"(?:{re.escape(self.identifier)}|{re.escape(self.configured_identifier)})"
        match = re.fullmatch(
            rf"/groups/{group}/(?:posts|permalink)/([A-Za-z0-9_-]+)/?",
            location.path,
        )
        try:
            valid_origin = (
                location.scheme == "https"
                and location.hostname in self.hosts
                and location.username is None
                and location.password is None
                and location.port in {None, 443}
            )
        except ValueError:
            return None
        if valid_origin and match:
            return match.group(1)
        return None

    def post_url(self, identifier: str) -> str:
        """Build a bounded source location from a validated source identifier."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
            raise AudreError("Facebook returned an invalid post identifier")
        return f"{self.url}posts/{identifier}/"


class FacebookData:
    """Accumulate allowlisted story fields and explicitly related comments for one target."""

    def __init__(self, target: FacebookTarget) -> None:
        self.target: FacebookTarget = target
        self.posts: dict[str, JsonObject] = {}
        self.comments: dict[str, JsonObject] = {}
        self.feedback_posts: dict[str, str] = {}
        self.comment_totals: dict[str, int] = {}
        self.terminal_comment_ids: dict[str, set[str]] = {}
        self.disabled_comment_notices: dict[str, str] = {}
        self.pending_comment_pages: set[str] = set()
        self.unfiltered_comment_posts: set[str] = set()

    @staticmethod
    def objects(value: JsonValue) -> Iterator[JsonObject]:
        """Traverse bounded source structures, excluding quoted/attached stories."""
        pending: list[tuple[JsonValue, int]] = [(value, 0)]
        visited = 0
        while pending:
            item, depth = pending.pop()
            visited += 1
            if visited > 200_000 or depth > 150:
                raise AudreError("Facebook source structure exceeds the parsing budget")
            if isinstance(item, dict):
                yield item
                pending.extend(
                    (child, depth + 1)
                    for key, child in item.items()
                    if key not in {"attached_story", "work_reposted_story", "comment_direct_parent"}
                    and isinstance(child, (dict, list))
                )
            elif isinstance(item, list):
                pending.extend(
                    (child, depth + 1) for child in item if isinstance(child, (dict, list))
                )

    @staticmethod
    def identifier(value: JsonValue | None) -> str | None:
        """Require actual scalar source IDs instead of synthesizing identity from content."""
        return value if isinstance(value, str) and value else None

    @staticmethod
    def object(value: JsonValue | None) -> JsonObject:
        """Treat unavailable optional source sections as unobserved values."""
        return value if isinstance(value, dict) else {}

    def ingest(self, text: str) -> None:
        """Parse JSON or newline-delimited page responses without logging their contents."""
        source = text.strip().removeprefix("for (;;);").strip()
        try:
            packets = [json.loads(source)]
        except json.JSONDecodeError:
            try:
                packets = [json.loads(line) for line in source.splitlines() if line.strip()]
            except json.JSONDecodeError as exc:
                raise AudreError("Facebook returned unreadable source data") from exc
        for packet in packets:
            self.consume(packet)

    def consume(self, packet: JsonValue) -> None:
        """Resolve target scope before accepting post content or comment relationships."""
        if isinstance(packet, dict):
            self.check_errors(packet)
        nodes = list(self.objects(packet))
        for node in nodes:
            if node.get("__typename") == "Group" and isinstance(node.get("url"), str):
                identifier = self.identifier(node.get("id"))
                if identifier and urlsplit(str(node["url"])).path.rstrip("/") == urlsplit(
                    self.target.url
                ).path.rstrip("/"):
                    self.target.identifier = identifier
        for node in nodes:
            identifier = self.identifier(node.get("post_id"))
            permalink = node.get("permalink_url")
            group = self.object(node.get("target_group")).get("id")
            if identifier and (
                (isinstance(permalink, str) and self.target.post_id(permalink) == identifier)
                or group == self.target.identifier
            ):
                self.posts.setdefault(identifier, {"id": identifier, "kind": "post"})
        for node in nodes:
            identifier = self.identifier(node.get("post_id"))
            if identifier in self.posts:
                self._story(identifier, node)
        self._comments(packet)

    @classmethod
    def check_errors(cls, packet: JsonObject) -> None:
        """Reject partial responses unless every failure is an unused, explicitly null comment share."""
        errors = packet.get("errors")
        if errors and (
            not isinstance(errors, list)
            or not all(cls.unused_comment_attachment(packet, error) for error in errors)
        ):
            raise AudreError("Facebook source response reported an error")

    @staticmethod
    def unused_comment_attachment(packet: JsonObject, error: JsonValue) -> bool:
        """Resolve relative or absolute error paths without accepting null-bubbled ancestors.

        Comment shares are excluded from both object traversal and comment extraction.
        Post shares, comment text, ancestry, and feed completion evidence remain required.
        """
        if not isinstance(error, dict):
            return False
        path = error.get("path")
        if not isinstance(path, list) or not path or path[-1] != "attached_story":
            return False
        prefix = packet.get("path")
        if isinstance(prefix, list) and prefix and path[: len(prefix)] == prefix:
            path = path[len(prefix) :]
        node = packet.get("data")
        for key in path[:-1]:
            if isinstance(node, dict) and isinstance(key, str) and key in node:
                node = node[key]
            elif (
                isinstance(node, list)
                and isinstance(key, int)
                and not isinstance(key, bool)
                and 0 <= key < len(node)
            ):
                node = node[key]
            else:
                return False
        return (
            isinstance(node, dict)
            and isinstance(node.get("id"), str)
            and bool(node["id"])
            and isinstance(node.get("legacy_fbid"), str)
            and str(node["legacy_fbid"]).isdecimal()
            and {"body", "created_time", "comment_direct_parent", "attached_story"} <= node.keys()
            and node["attached_story"] is None
            and "post_id" not in node
        )

    def _story(self, identifier: str, node: JsonObject) -> None:
        """Merge explicitly available post fragments without overwriting omitted values."""
        post = self.posts[identifier]
        if "message" in node:
            self._content(post, node["message"])
        self._attachments(post, node)
        shared = self.object(node.get("attached_story"))
        if shared:
            post["shared_post"] = True
            self._attachments(post, shared)
        if "creation_time" in node:
            post["posted_at"] = node["creation_time"]
        actors = node.get("actors")
        if isinstance(actors, list) and actors:
            author = self._author(self.object(actors[0]))
            if author:
                post["author"] = self.object(post.get("author")) | author
        feedback = self.object(node.get("feedback"))
        feedback_id = self.identifier(feedback.get("id"))
        if feedback_id:
            self.feedback_posts[feedback_id] = identifier

    @classmethod
    def _attachments(cls, destination: JsonObject, story: JsonObject) -> None:
        """Identify explicit story media without reading images, captions or unrelated thumbnails."""
        attachments = story.get("attachments")
        if not isinstance(attachments, list) or not attachments:
            return
        destination["has_attachment"] = True
        observed = destination.get("attachment_types", [])
        types = (
            {value for value in observed if isinstance(value, str)}
            if isinstance(observed, list)
            else set()
        )
        for attachment in attachments:
            source = cls.object(attachment)
            styled = cls.object(cls.object(source.get("styles")).get("attachment"))
            for media in (cls.object(source.get("media")), cls.object(styled.get("media"))):
                if isinstance(kind := media.get("__typename"), str):
                    types.add(kind)
        destination["attachment_types"] = [kind for kind in sorted(types)]

    @staticmethod
    def _post_placeholder(values: JsonObject) -> str | None:
        """Label verified non-text content explicitly as an AUDRE description, never extracted text."""
        image = values.get("attachment_types") == ["Photo"]
        if values.get("shared_post") is True:
            kind = "shared post with image" if image else "shared post"
        elif values.get("has_attachment") is True:
            kind = "image post" if image else "attachment-only post"
        else:
            return None
        return f"[AUDRE: {kind}; no accompanying text]"

    @staticmethod
    def _content(destination: JsonObject, message: JsonValue) -> None:
        """Preserve explicit absence while refusing to manufacture text from interface labels."""
        if isinstance(message, dict) and isinstance(message.get("text"), str):
            destination["content"] = message["text"]
        elif message is None:
            destination["content"] = None

    @staticmethod
    def _author(author: JsonObject) -> JsonObject:
        """Copy observed public author fields, dropping query/fragment tracking metadata."""
        result: JsonObject = {}
        name = author.get("name")
        if "name" in author and (name is None or isinstance(name, str)):
            result["name"] = name
        url = author.get("url")
        if url is None and "url" in author:
            result["url"] = None
        elif isinstance(url, str):
            location = urlsplit(url)
            if location.scheme in {"http", "https"} and location.hostname and not location.username:
                query = ""
                identifier = parse_qs(location.query).get("id", [""])[0]
                if location.path == "/profile.php" and identifier.isdecimal():
                    query = urlencode({"id": identifier})
                result["url"] = urlunsplit(
                    (location.scheme, location.netloc, location.path, query, "")
                )
        return result

    def _comments(self, packet: JsonValue) -> None:
        """Associate comments through containing stories, feedback IDs and explicit parents."""
        pending: list[tuple[JsonValue, str | None]] = [(packet, None)]
        while pending:
            value, inherited = pending.pop()
            if isinstance(value, list):
                pending.extend(
                    (child, inherited) for child in value if isinstance(child, (dict, list))
                )
                continue
            if not isinstance(value, dict):
                continue
            current = inherited
            post_id = self.identifier(value.get("post_id"))
            if post_id in self.posts:
                current = post_id
            opaque = self.identifier(value.get("id"))
            if opaque in self.feedback_posts:
                current = self.feedback_posts[opaque]
                self._disabled_comment_notice(value, current)
            if current is not None:
                self._comment_total(value, current)
            if opaque in self.comments:
                known_post = str(self.comments[opaque]["post"])
                if current is not None and current != known_post:
                    raise AudreError("Facebook comment has conflicting source-post relationships")
                current = known_post
            parent = self.object(value.get("comment_direct_parent"))
            parent_opaque = self.identifier(parent.get("id"))
            if parent_opaque in self.comments:
                parent_post = str(self.comments[parent_opaque]["post"])
                if current is not None and current != parent_post:
                    raise AudreError("Facebook reply points outside its source post")
                current = parent_post
            legacy = self.identifier(value.get("legacy_fbid"))
            if legacy is not None and not legacy.isdecimal():
                raise AudreError("Facebook returned an invalid comment identifier")
            if legacy and opaque and current:
                self._merge_comment(value, opaque, legacy, current, parent_opaque)
            pending.extend(
                (child, current)
                for key, child in value.items()
                if key not in {"attached_story", "work_reposted_story", "comment_direct_parent"}
                and isinstance(child, (dict, list))
            )

    def _comment_total(self, value: JsonObject, post_id: str) -> None:
        """Retain scoped total-count evidence conservatively across source fragments."""
        for key in ("comment_rendering_instance", "comment_rendering_instance_for_feed_location"):
            comments = self.object(self.object(value.get(key)).get("comments"))
            total = comments.get("total_count")
            if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
                self.comment_totals[post_id] = max(self.comment_totals.get(post_id, 0), total)
        if (
            self.identifier(value.get("id")) in self.feedback_posts
            and "comment_rendering_instance_for_feed_location" in value
        ):
            self._comment_pagination(
                self.object(value.get("comment_rendering_instance_for_feed_location")), post_id
            )
            self.terminal_comment_ids.pop(post_id, None)
            identities = self._terminal_comment_ids(
                self.object(value.get("comment_rendering_instance_for_feed_location"))
            )
            if identities is not None:
                self.terminal_comment_ids[post_id] = identities

    def _comment_pagination(self, rendering: JsonObject, post_id: str) -> None:
        """Retain positive page work until its known unfiltered connection reaches an end."""
        intent = self.object(rendering.get("selected_intent"))
        if intent:
            token = intent.get("intent_token")
            if isinstance(token, str) and token in {
                "CHRONOLOGICAL_UNFILTERED_INTENT_V1",
                "RANKED_UNFILTERED_INTENT_V1",
            }:
                self.unfiltered_comment_posts.add(post_id)
            else:
                self.unfiltered_comment_posts.discard(post_id)
        page = self.object(self.object(rendering.get("comments")).get("page_info"))
        if page.get("has_next_page") is True:
            self.pending_comment_pages.add(post_id)
        elif (
            page.get("has_next_page") is False
            and type(page.get("has_previous_page")) is bool
            and post_id in self.unfiltered_comment_posts
        ):
            self.pending_comment_pages.discard(post_id)

    @classmethod
    def _terminal_comment_edges(cls, rendering: JsonObject) -> list[JsonValue] | None:
        """Require terminal pagination, consistent counts and no hidden-work notices."""
        comments = cls.object(rendering.get("comments"))
        page = cls.object(comments.get("page_info"))
        edges = comments.get("edges")
        count, total = comments.get("count"), comments.get("total_count")
        if (
            rendering.get("geoblocked_comment_tombstones") != []
            or "intent_selection_footer_string" not in rendering
            or rendering["intent_selection_footer_string"] is not None
            or comments.get("filtering_footer_string") != ""
            or page.get("has_next_page") is not False
            or page.get("has_previous_page") is not False
            or not isinstance(edges, list)
            or type(count) is not int
            or type(total) is not int
            or not 0 <= count <= total <= len(edges)
        ):
            return None
        return edges

    def _disabled_comment_notice(self, value: JsonObject, post_id: str) -> None:
        """Bind a disabled-comment notice to complete, explicitly zero source feedback."""
        total = self.object(
            self.object(value.get("comment_rendering_instance")).get("comments")
        ).get("total_count")
        if (
            "comments_disabled_notice_renderer" in value
            or "comment_rendering_instance_for_feed_location" in value
            or (
                "have_comments_been_disabled" in value
                and value["have_comments_been_disabled"] is not True
            )
            or ("can_viewer_comment" in value and value["can_viewer_comment"] is not False)
            or ("comment_rendering_instance" in value and (type(total) is not int or total != 0))
        ):
            self.disabled_comment_notices.pop(post_id, None)
        notice = self.object(value.get("comments_disabled_notice_renderer"))
        text = self.object(notice.get("notice_message")).get("text")
        rendering = self.object(value.get("comment_rendering_instance_for_feed_location"))
        if (
            value.get("have_comments_been_disabled") is True
            and value.get("can_viewer_comment") is False
            and type(total) is int
            and total == 0
            and self._terminal_comment_edges(rendering) == []
            and isinstance(text, str)
            and text.strip()
        ):
            self.disabled_comment_notices[post_id] = text

    @classmethod
    def _terminal_reply_edges(cls, node: JsonObject) -> list[JsonValue] | None:
        """Require complete direct replies and reject missing, hidden or paginated work."""
        feedback = cls.object(node.get("feedback"))
        fields = cls.object(feedback.get("replies_fields"))
        count, total = fields.get("count"), fields.get("total_count")
        if (
            type(count) is not int
            or type(total) is not int
            or count != total
            or count < 0
            or fields.get("has_only_low_quality_comments") is not False
            or fields.get("filtering_footer_string", "") != ""
            or (count > 0 and "filtering_footer_string" not in fields)
        ):
            return None
        if "replies_connection" not in feedback:
            return [] if count == 0 and fields.get("filtering_footer_string") == "" else None
        connection = cls.object(feedback["replies_connection"])
        page = cls.object(connection.get("page_info"))
        edges = connection.get("edges")
        if (
            not isinstance(edges, list)
            or len(edges) != count
            or page.get("has_next_page") is not False
            or page.get("has_previous_page") is not False
        ):
            return None
        return edges

    @classmethod
    def _terminal_comment_ids(cls, rendering: JsonObject) -> set[str] | None:
        """Verify every supplied comment and reply through complete source connections."""
        edges = cls._terminal_comment_edges(rendering)
        if edges is None:
            return None
        if not edges:
            selected = cls.object(rendering.get("selected_intent"))
            return (
                set()
                if selected.get("intent_token") == "CHRONOLOGICAL_UNFILTERED_INTENT_V1"
                else None
            )
        identities: set[str] = set()
        opaque_ids: set[str] = set()
        pending: list[tuple[JsonValue, str | None]] = [
            (cls.object(edge).get("node"), None) for edge in edges
        ]
        while pending:
            value, expected_parent = pending.pop()
            node = cls.object(value)
            identifier = cls.identifier(node.get("legacy_fbid"))
            opaque = cls.identifier(node.get("id"))
            parent = cls.identifier(cls.object(node.get("comment_direct_parent")).get("id"))
            replies = cls._terminal_reply_edges(node)
            if (
                identifier is None
                or not identifier.isdecimal()
                or identifier in identities
                or opaque is None
                or opaque in opaque_ids
                or "comment_direct_parent" not in node
                or parent != expected_parent
                or (expected_parent is None and node["comment_direct_parent"] is not None)
                or replies is None
            ):
                return None
            identities.add(identifier)
            opaque_ids.add(opaque)
            pending.extend((cls.object(edge).get("node"), opaque) for edge in replies)
        return identities

    def terminal_comments(self, post_id: str) -> bool:
        """Require every supplied edge and reject other observed comments or larger totals."""
        identities = self.terminal_comment_ids.get(post_id)
        if identities is None or self.comment_totals.get(post_id, len(identities) + 1) > len(
            identities
        ):
            return False
        observed = [item for item in self.comments.values() if item["post"] == post_id]
        return (
            len(observed) == len(identities)
            and {str(item["id"]) for item in observed} == identities
            and all(item.get("parent_known") is True for item in observed)
        )

    def _merge_comment(
        self, value: JsonObject, opaque: str, legacy: str, current: str, parent_opaque: str | None
    ) -> None:
        """Merge explicitly observed comment fields after establishing source scope."""
        comment = self.comments.setdefault(opaque, {"id": legacy, "post": current})
        if comment["id"] != legacy:
            raise AudreError("Facebook comment has conflicting source identifiers")
        if comment["post"] != current:
            raise AudreError("Facebook comment has conflicting source-post relationships")
        parent_known = "comment_direct_parent" in value and (
            parent_opaque is not None
            or (value["comment_direct_parent"] is None and value.get("depth") in {None, 0})
        )
        if (
            parent_known
            and comment.get("parent_known") is True
            and comment.get("parent") != parent_opaque
        ):
            raise AudreError("Facebook comment has conflicting parent relationships")
        if "body" in value:
            self._content(comment, value["body"])
        if "created_time" in value:
            comment["posted_at"] = value["created_time"]
        if parent_known:
            comment["parent"] = parent_opaque
            comment["parent_known"] = True
        if value.get("depth") == 0:
            if parent_opaque is not None:
                raise AudreError("Facebook comment has contradictory parent information")
            comment["parent"] = None
            comment["parent_known"] = True
        author = self._author(self.object(value.get("author")))
        if author:
            comment["author"] = self.object(comment.get("author")) | author

    @staticmethod
    def timestamp(value: JsonValue | None) -> datetime | None:
        """Keep unknown dates unknown; convert only source-supplied numeric Unix times."""
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AudreError("Facebook returned an unsupported source timestamp")
        try:
            return datetime.fromtimestamp(value, UTC)
        except (ValueError, OverflowError, OSError) as exc:
            raise AudreError("Facebook returned an invalid source timestamp") from exc

    def thread(self, post_id: str) -> list[SourceItem]:
        """Return all observed ancestry or fail explicitly when source context is incomplete."""
        post = self.posts[post_id]
        if "content" not in post:
            raise AudreError("Facebook post text structure was not recognized")
        items = [self._item(post, "post", None, self.target.post_url(post_id))]
        emitted: dict[str, SourceReference] = {}
        pending = {key: value for key, value in self.comments.items() if value["post"] == post_id}
        while pending:
            ready = [
                (key, value)
                for key, value in pending.items()
                if value.get("parent_known") is True
                and "content" in value
                and (value.get("parent") is None or value.get("parent") in emitted)
            ]
            if not ready:
                break
            for key, value in ready:
                parent_id = value.get("parent")
                parent = (
                    emitted[str(parent_id)]
                    if parent_id is not None
                    else SourceReference(kind="post", id=post_id)
                )
                kind = "comment" if parent_id is None else "reply"
                item = self._item(
                    value, kind, parent, f"{self.target.post_url(post_id)}?comment_id={value['id']}"
                )
                items.append(item)
                emitted[key] = SourceReference(kind=kind, id=item.id)
                del pending[key]
        if pending:
            raise AudreError(
                "Facebook discussion has unresolved ancestry or unreadable comment content"
            )
        return items

    def _item(
        self, values: JsonObject, kind: str, parent: SourceReference | None, url: str
    ) -> SourceItem:
        """Keep transport IDs, relationship hints and authentication metadata out of payloads."""
        payload = {
            key: value for key, value in values.items() if key in {"id", "content", "author"}
        }
        payload["kind"] = kind
        if kind == "post" and payload.get("content") is None:
            payload["content"] = self._post_placeholder(values)
        return SourceItem.model_validate(
            {
                "kind": kind,
                "id": values["id"],
                "parent": parent,
                "root": (
                    SourceReference(kind="post", id=str(values["post"]))
                    if parent is not None
                    else None
                ),
                "payload": payload,
                "url": url,
                "posted_at": self.timestamp(values.get("posted_at")),
            }
        )
