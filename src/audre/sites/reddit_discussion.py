"""Read complete Reddit discussions in a verified inclusive comment view."""

from __future__ import annotations

from datetime import UTC, datetime
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, AuthenticationRequired
from audre.domain.interfaces import CollectionBrowserOperations
from audre.sites.collection import SourceItem
from audre.sites.discussion import DiscussionControl, DiscussionSnapshot, IndividualUnavailable
from audre.sites.discussion_dom import DiscussionDOM
from audre.sites.login import FormLoginSite
from audre.sites.reddit_data import RedditData, RedditTarget
from audre.sites.reddit_page import RedditPage
from audre.sites.traversal import TargetDeadline


class RedditDiscussion:
    """Own one thread's temporary source state while the shared queue drives traversal."""

    mode: str = """() => {
        const tree = document.querySelector('shreddit-comment-tree');
        const sort = document.querySelector('shreddit-comments-sort-dropdown');
        const dropdown = document.querySelector('shreddit-sort-dropdown[telemetry-source="comment_sort"]');
        const path = sort?.getAttribute('path');
        const selected = path ? new URL(path, location.href).searchParams.get('sort') : null;
        const focused = [...(tree?.querySelectorAll('shreddit-comment') || [])]
            .find(e=>e.getAttribute('thingid') === tree.getAttribute('thingid'));
        return {
            post: tree?.getAttribute('post-id'),
            total_comments: tree?.getAttribute('total-comments'),
            permalink: tree?.getAttribute('permalink'),
            focus: tree?.getAttribute('thingid'),
            focus_present: !!focused,
            focus_parent: focused?.getAttribute('parentid'),
            sort_available: !!sort || !!dropdown,
            inclusive: selected === 'new' || dropdown?.getAttribute('button-aria-label') === 'Sort by New'
        };
    }"""

    def __init__(
        self,
        browser: CollectionBrowserOperations,
        site: FormLoginSite,
        target: RedditTarget,
        post_id: str,
        deadline: TargetDeadline,
    ) -> None:
        if re.fullmatch(r"t3_[a-z0-9]+", post_id) is None:
            raise AudreError("Invalid Reddit discussion source identifier")
        self.browser: CollectionBrowserOperations = browser
        self.site: FormLoginSite = site
        self.target: RedditTarget = target
        self.post_id: str = post_id
        self.deadline: TargetDeadline = deadline
        self.data: RedditData = RedditData(target)
        self.continuation_urls: set[str] = set()
        self.context_urls: set[str] = set()
        self.read_urls: set[str] = set()
        self.discarded_comments: dict[str, str | None] = {}
        self.dom: DiscussionDOM = DiscussionDOM(
            browser,
            "[...document.querySelectorAll('shreddit-post, shreddit-comment-tree')]",
            deadline,
        )

    def canonical_url(self, url: str) -> str:
        """Keep only this thread's ordinary source navigation and required comment-view parameters."""
        canonical = self.target.source_url(url, self.post_id)
        path = urlsplit(canonical).path.strip("/").split("/")
        base = f"{self.target.url}comments/{self.post_id[3:]}/"
        if len(path) > 6:
            raise AudreError("Reddit continuation path was not recognized")
        if len(path) == 6:
            comment_id = path[-1]
            if re.fullmatch(r"[a-z0-9]+", comment_id) is None:
                raise AudreError("Reddit continuation has an invalid comment identifier")
            base += f"comment/{comment_id}/"
        query = parse_qs(urlsplit(url).query)
        values = {"sort": "new"}
        if query.get("force-legacy-sct") == ["1"]:
            values["force-legacy-sct"] = "1"
        context = query.get("context")
        if context is not None:
            if len(context) != 1 or not context[0].isdecimal():
                raise AudreError("Reddit continuation has an invalid context parameter")
            values["context"] = context[0]
        return base + "?" + urlencode(values)

    def ready(self) -> None:
        """Verify authentication and the source thread before accepting any expansion outcome."""
        self.deadline.check()
        location = urlsplit(self.browser.url)
        if self.target.valid_origin(self.browser.url) and (
            location.path.rstrip("/") == urlsplit(self.site.login_url).path.rstrip("/")
            or any(path in location.path for path in self.site.challenge_paths)
        ):
            raise AuthenticationRequired("Reddit session requires login", site=self.site.name)
        if self.target.post_id(self.browser.url) != self.post_id:
            raise AudreError("Reddit discussion navigation left the requested thread")
        self.site.require_authenticated(self.browser, timeout_ms=self.deadline.timeout_ms())
        unavailable = self.browser.evaluate("""() => {
            if (document.querySelector('shreddit-post,shreddit-comment')) return null;
            const text = document.body.innerText.toLowerCase();
            if (text.includes('this post was deleted by the person who originally posted it')) return 'deleted';
            if (text.includes('this post has been removed by the moderators')) return 'removed';
            return null;
        }""")
        if isinstance(unavailable, str) and unavailable in {"deleted", "removed"}:
            raise IndividualUnavailable(
                self.post_id, "deleted" if unavailable == "deleted" else "removed"
            )
        if self.browser.evaluate(RedditPage.unavailable):
            raise AudreError("Reddit discussion surface is unavailable")

    def open(self, url: str) -> None:
        """Request New comments through ordinary navigation and verify the returned mode later."""
        self.deadline.check()
        self.browser.navigate(self.canonical_url(url))
        self.ready()
        self.browser.wait_visible("shreddit-post", timeout_ms=self.deadline.timeout_ms())
        self.browser.wait_until(
            "document.querySelector('shreddit-comment-tree') !== null",
            timeout_ms=self.deadline.timeout_ms(),
        )

    def read(self) -> DiscussionSnapshot:
        """Consume settled source markup and expose only visible, scoped continuation work."""
        self.ready()
        state = self.dom.read()
        mode = self.browser.evaluate(self.mode)
        if not isinstance(mode, dict):
            raise AudreError("Reddit discussion identity was not verified")
        focused = self.focused_continuation(mode)
        if mode.get("post") != self.post_id and not focused:
            raise AudreError("Reddit discussion identity was not verified")
        self.data.consume(self.browser.evaluate(RedditPage.snapshot), expected_post=self.post_id)
        if focused and mode.get("focus") not in self.data.comments:
            raise AudreError("Reddit focused continuation lacks its source comment")
        if state.collapsed and not state.controls:
            raise AudreError("Reddit collapsed comments have no recognized expansion control")
        if any(identifier != self.post_id for identifier in self.data.posts):
            raise AudreError("Reddit discussion source contains another post")
        comments = [item for item in self.data.comments.values() if item.post == self.post_id]
        empty = (
            mode.get("total_comments") == "0"
            and mode.get("sort_available") is False
            and not comments
            and not state.controls
            and not state.continuations
            and not state.collapsed
            and not state.busy
        )
        inclusive = mode.get("inclusive") is True or focused or empty
        if inclusive:
            self.read_urls.add(self.canonical_url(self.browser.url))
        parents = self.missing_parent_urls()
        continuations = [*state.continuations, *parents]
        if inclusive:
            self.continuation_urls.update(self.canonical_url(url) for url in continuations)
            self.context_urls.update(parents)
        return DiscussionSnapshot(
            post_id=self.post_id,
            inclusive=inclusive,
            settled=not state.busy,
            identities=[self.post_id, *(item.id for item in comments)],
            content_revisions=[
                self.dom.fingerprint(self.data.posts[self.post_id].model_dump()),
                *(self.dom.fingerprint(item.model_dump()) for item in comments),
            ],
            controls=state.controls,
            continuations=continuations,
        )

    def focused_continuation(self, mode: JsonObject) -> bool:
        """Verify a source-linked focused subtree or feed context against its established root."""
        location = urlsplit(self.browser.url)
        query = parse_qs(location.query)
        permalink = mode.get("permalink")
        focus = mode.get("focus")
        return (
            (
                (
                    query.get("force-legacy-sct") == ["1"]
                    and self.canonical_url(self.browser.url) in self.continuation_urls
                )
                or (
                    self.canonical_url(self.browser.url) in self.context_urls
                    and self.post_id in self.data.posts
                )
            )
            and mode.get("post") in {None, self.post_id}
            and mode.get("sort_available") is False
            and mode.get("focus_present") is True
            and isinstance(mode.get("focus_parent"), str)
            and isinstance(permalink, str)
            and self.target.post_id(permalink) == self.post_id
            and isinstance(focus, str)
            and re.fullmatch(r"t1_[a-z0-9]+", focus) is not None
            and location.path.rstrip("/").rsplit("/", 1)[-1] == focus[3:]
        )

    def missing_parent_urls(self) -> list[str]:
        """Follow explicit parent permalinks when a context page omits an earlier ancestor."""
        links: dict[str, None] = {}
        for comment in self.data.comments.values():
            parent = comment.parent
            if (
                parent is None
                or not parent.startswith("t1_")
                or parent in self.data.comments
                or comment.parent_url is None
            ):
                continue
            canonical = self.canonical_url(comment.parent_url)
            if urlsplit(canonical).path.rstrip("/").rsplit("/", 1)[-1] != parent[3:]:
                raise AudreError("Reddit parent permalink contradicts its source identity")
            if canonical not in self.read_urls:
                links[canonical] = None
        return list(links)

    def expand(self, control: DiscussionControl) -> None:
        """Click the current source-derived selector through normal paced browser actions."""
        self.deadline.check()
        self.browser.click(control.selector)

    def items(self) -> list[SourceItem]:
        """Exclude unresolved branches after traversal, retaining their diagnostic identities."""
        self.discarded_comments.clear()
        items = self.data.thread(self.post_id, discarded=self.discarded_comments)
        observed = datetime.now(UTC)
        return [item.model_copy(update={"observed_at": observed}) for item in items]
