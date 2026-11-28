"""Normalize scoped Reddit page observations while preserving immediate comment parents."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

from pydantic import Field, JsonValue, ValidationError

from audre.domain.contracts import Contract, JsonObject
from audre.domain.errors import AudreError, ConfigurationError
from audre.sites.collection import SourceItem, SourceReference


class RedditTarget:
    """Keep subreddit identity case-insensitive and constrain all thread navigation."""

    origin = "https://www.reddit.com"
    hosts = {"reddit.com", "www.reddit.com"}

    def __init__(self, url: str) -> None:
        location = urlsplit(url)
        match = re.fullmatch(r"/r/([A-Za-z0-9_]+)/?", location.path)
        if not self.valid_origin(url) or match is None:
            raise ConfigurationError("Reddit target must be an HTTPS subreddit URL")
        self.name = match.group(1).lower()
        self.url = f"{self.origin}/r/{self.name}/"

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
    """A comment's nearest containing comment supplies its explicit immediate parent."""

    id: str
    post: str
    parent: str | None
    depth: int = Field(ge=0, le=10000)
    url: str
    body: str | None
    posted: str | None
    author: str | None


class RedditSnapshot(Contract):
    """Bound the page observation before it enters temporary collection state."""

    posts: list[RedditPost] = Field(max_length=2000)
    comments: list[RedditComment] = Field(max_length=20000)
    continuations: list[str] = Field(max_length=2000)


class RedditData:
    """Accumulate observed threads without guessing missing content or parent identity."""

    def __init__(self, target: RedditTarget) -> None:
        self.target = target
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
            if comment.post not in self.posts:
                continue
            if not re.fullmatch(r"t1_[a-z0-9]+", comment.id):
                raise AudreError("Reddit returned an invalid comment identifier")
            if comment.parent is not None and not re.fullmatch(r"t1_[a-z0-9]+", comment.parent):
                raise AudreError("Reddit returned an invalid parent identifier")
            if comment.depth == 0 and comment.parent is not None:
                raise AudreError("Reddit comment has contradictory depth and parent information")
            previous = self.comments.get(comment.id)
            if previous and (previous.post, previous.parent) != (comment.post, comment.parent):
                raise AudreError("Reddit comment has conflicting parent relationships")
            self.target.source_url(comment.url, comment.post)
            self.comments[comment.id] = comment
        for url in snapshot.continuations:
            if self.target.post_id(url) in self.posts:
                self.continuations[url] = None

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

    def thread(self, identifier: str, max_comments: int) -> tuple[list[SourceItem], int]:
        """Return a bounded parent-complete thread and count omitted observed comments."""
        post = self.posts[identifier]
        if post.title is None:
            raise AudreError("Reddit post title was not recognized")
        content = post.title + (f"\n\n{post.body}" if post.body else "")
        items = [
            SourceItem(
                kind="post",
                id=post.id,
                payload=self.payload(post.id, "post", content, post.author),
                url=self.target.source_url(post.url, post.id),
                posted_at=self.timestamp(post.posted),
            )
        ]
        emitted: dict[str, SourceReference] = {}
        pending = {key: item for key, item in self.comments.items() if item.post == identifier}
        while pending and len(emitted) < max_comments:
            ready = [
                item
                for item in pending.values()
                if item.body is not None
                and ((item.depth == 0 and item.parent is None) or item.parent in emitted)
            ]
            if not ready:
                break
            for comment in ready[: max_comments - len(emitted)]:
                parent = (
                    emitted[comment.parent]
                    if comment.parent
                    else SourceReference(kind="post", id=post.id)
                )
                kind = "comment" if comment.parent is None else "reply"
                item = SourceItem(
                    kind=kind,
                    id=comment.id,
                    parent=parent,
                    payload=self.payload(comment.id, kind, str(comment.body), comment.author),
                    url=self.target.source_url(comment.url, post.id),
                    posted_at=self.timestamp(comment.posted),
                )
                items.append(item)
                emitted[comment.id] = SourceReference(kind=kind, id=comment.id)
                del pending[comment.id]
        return items, len(pending)
