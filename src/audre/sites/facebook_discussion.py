"""Read Facebook discussions through verified comment coverage and bounded source capture."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime
import json
from time import monotonic
from typing import Self
from urllib.parse import urlsplit

from playwright.sync_api import TimeoutError as BrowserTimeout

from audre.domain.errors import AudreError, AuthenticationRequired
from audre.domain.interfaces import CollectionBrowserOperations, ResponseMessages
from audre.sites.collection import SourceItem
from audre.sites.discussion import DiscussionControl, DiscussionSnapshot, IndividualUnavailable
from audre.sites.discussion_dom import DiscussionDOM
from audre.sites.facebook_data import FacebookData, FacebookTarget
from audre.sites.facebook_page import FacebookPage
from audre.sites.login import FormLoginSite
from audre.sites.traversal import TargetDeadline


class FacebookDiscussion:
    """Capture source responses before navigation and keep all controls inside the active post."""

    roots: str = """(() => {
        const visible = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
        const visibleDialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible);
        const dialogs = visibleDialogs.filter(e=>!visibleDialogs.some(other=>other!==e && e.contains(other)));
        if (dialogs.length > 1) throw new Error('Ambiguous active discussion dialogs');
        return dialogs.length ? dialogs : [...document.querySelectorAll('main,[role="main"]')];
    })()"""
    all_comments: str = (
        '[role="button"]:visible:is(:text-is("All comments"),:has(:text-is("All comments")))'
    )
    sort_control: str = (
        '[role="button"]:visible:is(:text-is("Most relevant"),:has(:text-is("Most relevant")),:text-is("Newest"),:has(:text-is("Newest")))'
    )
    active_dialog: str = '[role="dialog"]:visible:not(:has([role="dialog"]:visible))'
    unavailable_dialog: str = """() => {
        const visible = e => e.getClientRects().length > 0
            && getComputedStyle(e).visibility !== 'hidden';
        const visibleDialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible);
        const dialogs = visibleDialogs.filter(dialog =>
            !visibleDialogs.some(other => other !== dialog && dialog.contains(other)));
        if (dialogs.length !== 1) return false;
        const dialog = dialogs[0];
        if ([...dialog.querySelectorAll('[role="feed"],[role="article"]')].some(visible))
            return false;
        return [...dialog.querySelectorAll('*')].some(element => visible(element)
            && (element.innerText || '').trim().toLowerCase()
                === "this page isn't available right now");
    }"""

    def __init__(
        self,
        browser: CollectionBrowserOperations,
        site: FormLoginSite,
        target: FacebookTarget,
        post_id: str,
        deadline: TargetDeadline,
    ) -> None:
        target.post_url(post_id)
        self.browser: CollectionBrowserOperations = browser
        self.site: FormLoginSite = site
        self.target: FacebookTarget = target
        self.post_id: str = post_id
        self.deadline: TargetDeadline = deadline
        self.data: FacebookData = FacebookData(target)
        self.page: FacebookPage = FacebookPage(browser, self.data)
        self.dom: DiscussionDOM = DiscussionDOM(browser, self.roots, deadline)
        self.stack: ExitStack[bool | None] = ExitStack()
        self.responses: ResponseMessages | None = None

    def __enter__(self) -> Self:
        """Observe only requests made by the normal browser interaction, before opening the post."""
        self.responses = self.stack.enter_context(
            self.browser.capture_responses("https://www.facebook.com/api/graphql/")
        )
        return self

    def __exit__(self, *args: object) -> None:
        """Detach capture before the owning browser closes, including failed discussions."""
        self.stack.close()
        self.responses = None

    def canonical_url(self, url: str) -> str:
        """Reject other groups/posts and remove tracking parameters from discussion navigation."""
        if self.target.post_id(url) != self.post_id:
            raise AudreError("Facebook discussion link is outside its target post")
        return self.target.post_url(self.post_id)

    def scope(self) -> str:
        """Select the single visible discussion dialog, otherwise the standalone main surface."""
        count = self.browser.count(self.active_dialog)
        if count > 1:
            raise AudreError("Facebook active discussion dialog is ambiguous")
        return self.active_dialog if count else ':is(main,[role="main"]):visible'

    def empty(self) -> bool:
        """Require scoped zero-total metadata and a visible empty or disabled-comment notice."""
        if self.data.comment_totals.get(self.post_id) != 0 or any(
            item["post"] == self.post_id for item in self.data.comments.values()
        ):
            return False
        scope = self.scope()
        notice = self.data.disabled_comment_notices.get(self.post_id)
        return self.browser.visible(
            f'{scope} :is(:text-is("No comments yet"),'
            + ':text-matches("^.+ turned off commenting for this post[.]$"))'
        ) or (
            notice is not None
            and self.browser.visible(f"{scope} :text-is({json.dumps(notice, ensure_ascii=False)})")
        )

    def ready(self) -> None:
        """Distinguish explicit individual exclusion from login, scope or extraction failure."""
        self.deadline.check()
        location = urlsplit(self.browser.url)
        if (
            location.scheme == "https"
            and location.netloc == "www.facebook.com"
            and any(path in location.path for path in (*self.site.challenge_paths, "/login"))
        ):
            raise AuthenticationRequired("Facebook session requires login", site=self.site.name)
        if self.target.post_id(self.browser.url) != self.post_id:
            raise AudreError("Facebook discussion navigation left its target post")
        self.site.require_authenticated(self.browser, timeout_ms=self.deadline.timeout_ms())
        if self.browser.evaluate(FacebookPage.unavailable) or self.browser.evaluate(
            self.unavailable_dialog
        ):
            raise IndividualUnavailable(self.post_id, "unavailable")

    def menu_less(self) -> bool:
        """Accept terminal supplied comments only when the active discussion has no sorter."""
        scope = self.scope()
        return (
            self.data.terminal_comments(self.post_id)
            and not self.browser.visible(f"{scope} {self.sort_control}")
            and not self.browser.visible(f"{scope} {self.all_comments}")
        )

    def open(self, url: str) -> None:
        """Select All comments unless the discussion already proves complete coverage."""
        if self.responses is None:
            raise AudreError("Facebook discussion requires active browser response capture")
        self.deadline.check()
        FacebookPage.navigate(
            self.browser,
            self.canonical_url(url),
            ready=self.ready,
            deadline=self.deadline,
        )
        self.browser.wait_visible(
            ':is(main,[role="main"],[role="dialog"]):visible',
            timeout_ms=self.deadline.timeout_ms(),
        )
        self.page.seen.clear()
        self.page.read(self.responses)
        scope = self.scope()
        selected = f"{scope} {self.all_comments}"
        if self.empty() or self.menu_less():
            return
        if not self.browser.visible(selected):
            sort = f"{scope} {self.sort_control}"
            self.browser.wait_visible(sort, timeout_ms=self.deadline.timeout_ms())
            if self.browser.count(sort) != 1:
                raise AudreError("Facebook comment sort control is ambiguous")
            self.browser.click(sort)
            option = '[role="menuitem"]:visible:has(:text-is("All comments"))'
            self.browser.wait_visible(option, timeout_ms=self.deadline.timeout_ms())
            if self.browser.count(option) != 1:
                raise AudreError("Facebook inclusive sort choice is ambiguous")
            self.browser.click(option)
        self.browser.wait_visible(selected, timeout_ms=self.deadline.timeout_ms())

    def read(self) -> DiscussionSnapshot:
        """Drain source responses after settled loading, then expose current scoped work."""
        self.ready()
        state = self.dom.read()
        self.page.read(self.responses)
        if self.post_id in self.data.pending_comment_pages and not state.controls:
            ready_until = monotonic() + self.deadline.timeout_ms() / 1000
            while self.post_id in self.data.pending_comment_pages and not state.controls:
                self.deadline.check()
                if monotonic() >= ready_until:
                    raise BrowserTimeout(
                        "Facebook pending comment pagination did not become available"
                    )
                observed = len(self.data.comments)
                articles = f'{self.scope()} [role="article"]'
                if self.browser.count(articles):
                    self.browser.scroll(
                        900,
                        selector=f"{articles} >> nth=-1",
                        timeout_ms=self.deadline.timeout_ms(),
                    )
                state = self.dom.read()
                self.page.read(self.responses)
                if len(self.data.comments) > observed:
                    ready_until = monotonic() + self.deadline.timeout_ms() / 1000
        if self.post_id not in self.data.posts:
            raise AudreError("Facebook discussion source post was not recognized")
        links = self.browser.evaluate(
            "() => (" + self.roots + """).flatMap(e=>[...e.querySelectorAll('a[href]')].filter(a=>{
                const article = a.closest('[role="article"]');
                const prose = a.closest('[dir="auto"]');
                return !article || !prose || !article.contains(prose);
            }).map(a=>a.href))"""
        )
        if not isinstance(links, list):
            raise AudreError("Facebook discussion source links were not recognized")
        for link in links:
            if isinstance(link, str):
                identifier = self.target.post_id(link)
                if identifier is not None and identifier != self.post_id:
                    raise AudreError("Facebook active surface contains another source discussion")
        comments = {
            key: item for key, item in self.data.comments.items() if item["post"] == self.post_id
        }
        return DiscussionSnapshot(
            post_id=self.post_id,
            inclusive=(
                self.browser.visible(f"{self.scope()} {self.all_comments}")
                or self.empty()
                or self.menu_less()
            ),
            settled=not state.busy,
            identities=[self.post_id, *(str(item["id"]) for item in comments.values())],
            content_revisions=[
                self.dom.fingerprint(self.data.posts[self.post_id]),
                *(self.dom.fingerprint(item) for item in comments.values()),
            ],
            controls=state.controls,
            continuations=state.continuations,
        )

    def expand(self, control: DiscussionControl) -> None:
        """Revalidate the source token after pacing before clicking its current control."""
        self.deadline.check()
        self.browser.click(lambda: self.dom.resolve(control.token))

    def items(self) -> list[SourceItem]:
        """Require every observed comment's explicit context before completing the discussion."""
        items = self.data.thread(self.post_id)
        observed = datetime.now(UTC)
        return [item.model_copy(update={"observed_at": observed}) for item in items]
