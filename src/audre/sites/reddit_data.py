"""Normalize scoped Reddit page observations while preserving immediate comment parents."""

from __future__ import annotations

import re
from typing import Literal
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

from pydantic import Field, JsonValue, ValidationError

from audre.domain.contracts import Contract, JsonObject
from audre.domain.errors import AudreError, ConfigurationError
from audre.sites.collection import SourceItem, SourceReference


class RedditTarget:
    """Keep subreddit identity case-insensitive and constrain all thread navigation."""

    origin: str = "https://www.reddit.com"
    hosts: set[str] = {"reddit.com", "www.reddit.com"}

    def __init__(self, url: str) -> None:
        location = urlsplit(url)
        match = re.fullmatch(r"/r/([A-Za-z0-9_]+)/?", location.path)
        if not self.valid_origin(url) or match is None:
            raise ConfigurationError("Reddit target must be an HTTPS subreddit URL")
        self.name: str = match.group(1).lower()
        self.url: str = f"{self.origin}/r/{self.name}/"

    @classmethod
    def valid_origin(cls, url: str) -> bool:
        """Reject credentials, other origins and invalid ports before following links."""
        try:
            location = urlsplit(url)
            return (
                location.scheme == "https"
                and location.hostname in cls.hosts
                and location.username is None
                and location.password is None
                and location.port in {None, 443}
            )
        except ValueError:
            return False

    def post_id(self, url: str) -> str | None:
        """Resolve only source links inside this subreddit, including comment permalinks."""
        absolute = urljoin(self.origin, url)
        location = urlsplit(absolute)
        match = re.fullmatch(
            rf"/r/{re.escape(self.name)}/comments/([a-z0-9]+)(?:/[^/?#]*)*/?",
            location.path,
            re.IGNORECASE,
        )
        return f"t3_{match.group(1).lower()}" if self.valid_origin(absolute) and match else None

    def source_url(self, url: str, post_id: str) -> str:
        """Retain the source path and discard tracking queries/fragments."""
        if self.post_id(url) != post_id:
            raise AudreError("Reddit source URL is outside its thread")
        return urlunsplit(
            ("https", "www.reddit.com", urlsplit(urljoin(self.origin, url)).path, "", "")
        )

    def record_url(self, url: str, post_id: str, comment_id: str | None = None) -> str:
        """Use stable source IDs instead of view-specific title slugs for published links."""
        source = self.source_url(url, post_id)
        base = f"{self.url}comments/{post_id[3:]}/"
        if comment_id is None:
            return base
        if (
            re.fullmatch(r"t1_[a-z0-9]+", comment_id) is None
            or urlsplit(source).path.rstrip("/").rsplit("/", 1)[-1] != comment_id[3:]
        ):
            raise AudreError("Reddit comment URL contradicts its source identity")
        return f"{base}comment/{comment_id[3:]}/"


class RedditPost(Contract):
    """Allowlisted attributes and content from one source post element."""

    id: str
    subreddit: str
    url: str
    title: str | None
    body: str | None
    posted: str | None
    author: str | None


class RedditComment(Contract):
    """Explicit source attributes and enclosing comment structure identify immediate parents."""

    id: str
    post: str
    parent: str | None
    parent_url: str | None = None
    depth: int = Field(ge=0)
    url: str | None
    body: str | None
    posted: str | None
    author: str | None
    unavailable: Literal["deleted", "removed"] | None = None


class RedditSnapshot(Contract):
    """Bound the page observation before it enters temporary collection state."""

    posts: list[RedditPost] = Field(max_length=2000)
    comments: list[RedditComment] = Field(max_length=20000)
    continuations: list[str] = Field(max_length=2000)


class RedditData:
    """Accumulate observed threads without guessing missing content or parent identity."""

    def __init__(self, target: RedditTarget) -> None:
        self.target: RedditTarget = target
        self.posts: dict[str, RedditPost] = {}
        self.comments: dict[str, RedditComment] = {}
        self.continuations: dict[str, None] = {}

    def consume(self, value: JsonValue, *, expected_post: str | None = None) -> None:
        """Validate source shape and reject contradictory identities across observations."""
        try:
            snapshot = RedditSnapshot.model_validate(value)
        except ValidationError as exc:
            raise AudreError("Reddit page structure was not recognized") from exc
        if expected_post is not None and not any(
            post.id == expected_post and post.subreddit.lower() == f"r/{self.target.name}"
            for post in snapshot.posts
        ):
            raise AudreError("Reddit thread source structure was not recognized")
        for post in snapshot.posts:
            if post.subreddit.lower() != f"r/{self.target.name}":
                continue
            if (
                not re.fullmatch(r"t3_[a-z0-9]+", post.id)
                or self.target.post_id(post.url) != post.id
            ):
                raise AudreError("Reddit post identity does not match its source URL")
            self.posts[post.id] = post
        for comment in snapshot.comments:
            self.consume_comment(comment)
        for url in snapshot.continuations:
            if self.target.post_id(url) in self.posts:
                self.continuations[url] = None

    def consume_comment(self, comment: RedditComment) -> None:
        """Validate one scoped source comment or explicit tombstone and merge its parent evidence."""
        if comment.post not in self.posts:
            return
        if not re.fullmatch(r"t1_[a-z0-9]+", comment.id):
            raise AudreError("Reddit returned an invalid comment identifier")
        if comment.parent is not None and not re.fullmatch(r"t[13]_[a-z0-9]+", comment.parent):
            raise AudreError("Reddit returned an invalid parent identifier")
        if (
            comment.parent is not None
            and comment.parent.startswith("t3_")
            and comment.parent != comment.post
        ):
            raise AudreError("Reddit comment points outside its source post")
        previous = self.comments.get(comment.id)
        if previous:
            previous_parent = previous.parent or (previous.post if previous.depth == 0 else None)
            current_parent = comment.parent or (comment.post if comment.depth == 0 else None)
            if previous.post != comment.post or (
                previous_parent is not None
                and current_parent is not None
                and previous_parent != current_parent
            ):
                raise AudreError("Reddit comment has conflicting parent relationships")
            if current_parent is None and previous_parent is not None:
                comment = comment.model_copy(
                    update={"parent": previous.parent, "depth": previous.depth}
                )
        if comment.url is not None:
            self.target.source_url(comment.url, comment.post)
        elif comment.unavailable is None:
            raise AudreError("Reddit readable comment lacks its source URL")
        self.comments[comment.id] = comment

    @staticmethod
    def timestamp(value: str | None) -> datetime | None:
        """Parse explicit source times and retain unknown dates without observation-time guesses."""
        if value is None:
            return None
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                raise ValueError("Missing timezone")
            return parsed.astimezone(UTC)
        except ValueError as exc:
            raise AudreError("Reddit returned an invalid source timestamp") from exc

    @staticmethod
    def payload(identifier: str, kind: str, content: str, author: str | None) -> JsonObject:
        """Keep source text and public author name while excluding interface and transport fields."""
        value: JsonObject = {"id": identifier, "kind": kind, "content": content}
        if author is not None:
            value["author"] = {"name": author}
        return value

    def post_item(self, identifier: str) -> SourceItem:
        """Return the observed post without requiring a comment sample or thread expansion."""
        post = self.posts[identifier]
        if post.title is None:
            raise AudreError("Reddit post title was not recognized")
        content = post.title + (f"\n\n{post.body}" if post.body else "")
        return SourceItem(
            kind="post",
            id=post.id,
            payload=self.payload(post.id, "post", content, post.author),
            url=self.target.record_url(post.url, post.id),
            posted_at=self.timestamp(post.posted),
        )

    def thread(
        self, identifier: str, *, discarded: dict[str, str | None] | None = None
    ) -> list[SourceItem]:
        """Return explicit ancestry, optionally reporting orphan branches after complete traversal."""
        post = self.posts[identifier]
        items = [self.post_item(identifier)]
        emitted: dict[str, SourceReference] = {}
        comments = {key: item for key, item in self.comments.items() if item.post == identifier}
        self.validate_ancestry(comments)
        unavailable = {
            key: item
            for key, item in self.comments.items()
            if item.post == identifier and item.unavailable is not None and item.body is None
        }
        pending = {
            key: item
            for key, item in self.comments.items()
            if item.post == identifier and key not in unavailable
        }
        while pending:
            ready = [
                item
                for item in pending.values()
                if item.body is not None
                and (
                    item.parent == item.post
                    or (item.depth == 0 and item.parent is None)
                    or item.parent in emitted
                    or item.parent in unavailable
                )
            ]
            if not ready:
                break
            for comment in ready:
                parent_is_post = comment.parent in {None, post.id}
                missing = unavailable.get(comment.parent or "")
                parent = (
                    SourceReference(kind="comment", id=missing.id)
                    if missing is not None
                    else (
                        emitted[comment.parent]
                        if comment.parent is not None and not parent_is_post
                        else SourceReference(kind="post", id=post.id)
                    )
                )
                kind = "comment" if parent_is_post else "reply"
                item = SourceItem(
                    kind=kind,
                    id=comment.id,
                    parent=parent,
                    root=SourceReference(kind="post", id=post.id),
                    payload=self.payload(comment.id, kind, str(comment.body), comment.author),
                    url=(
                        self.target.record_url(comment.url, post.id, comment.id)
                        if comment.url is not None
                        else None
                    ),
                    posted_at=self.timestamp(comment.posted),
                    parent_unavailable_reason=missing.unavailable if missing else None,
                    parent_verified_at=datetime.now(UTC) if missing else None,
                )
                items.append(item)
                emitted[comment.id] = SourceReference(kind=kind, id=comment.id)
                del pending[comment.id]
        if discarded is not None:
            for key, comment in list(pending.items()):
                ancestor = comment
                while ancestor.parent is not None and ancestor.parent in comments:
                    ancestor = comments[ancestor.parent]
                if ancestor.parent != identifier and not (
                    ancestor.parent is None and ancestor.depth == 0
                ):
                    discarded[key] = ancestor.parent
                    del pending[key]
        if pending:
            raise AudreError(
                "Reddit discussion has unresolved ancestry or unreadable comment content"
            )
        return items

    @staticmethod
    def validate_ancestry(comments: dict[str, RedditComment]) -> None:
        """Reject cycles even when a source-confirmed unavailable parent has no record body."""
        checked: set[str] = set()
        for identifier in comments:
            path: set[str] = set()
            current: str | None = identifier
            while current is not None and current in comments and current not in checked:
                if current in path:
                    raise AudreError("Reddit discussion has cyclic source ancestry")
                path.add(current)
                current = comments[current].parent
            checked.update(path)
