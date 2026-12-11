"""Verify complete Facebook discussions through real headless UI actions and source capture."""

from __future__ import annotations

import json
from pathlib import Path
from contextlib import AbstractContextManager
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Error as BrowserError, Route, TimeoutError as BrowserTimeout

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserWorker
from audre.domain.contracts import JsonObject
from audre.domain.errors import AudreError, AuthenticationRequired
from audre.domain.interfaces import ResponseMessages
from audre.sites.discussion import DiscussionTraversal, IndividualUnavailable
from audre.sites.discussion_dom import DiscussionDOM
from audre.sites.facebook import Facebook
from audre.sites.facebook_data import FacebookData, FacebookTarget
from audre.sites.facebook_discussion import FacebookDiscussion
from audre.sites.recovery import ReadRecovery
from audre.domain.interfaces import CollectionBrowserOperations
from audre.sites.discussion import DiscussionResult
from audre.sites.traversal import TargetDeadline
from .test_facebook_data import (
    comment,
    disabled_notice_story,
    final_comment_page,
    inclusive_empty_story,
    menu_less_story,
    menu_less_reply_story,
    paginated_story,
)


class DelayedPaginationFixture:
    """Delay a source-confirmed next-page control beyond the initial quiet DOM snapshot."""

    def __init__(
        self, available: bool = True, automatic: bool = False, scrolling: bool = False
    ) -> None:
        self.available: bool = available
        self.automatic: bool = automatic
        self.scrolling: bool = scrolling
        self.requests: int = 0

    def route(self, route: Route) -> None:
        """Serve initial feedback and a continuation reached only by its normal UI control."""
        if "/api/graphql/" in route.request.url:
            self.requests += 1
            packet = final_comment_page()
            if self.scrolling:
                rendering = FacebookData.object(
                    packet["comment_rendering_instance_for_feed_location"]
                )
                connection = FacebookData.object(rendering["comments"])
                connection["edges"] = [{"node": comment(str(100 + self.requests))}]
                connection["page_info"] = {
                    "has_next_page": self.requests < 2,
                    "has_previous_page": True,
                }
            route.fulfill(content_type="application/json", body=json.dumps(packet))
            return
        script = (
            """let loaded = 0, loading = false;
        async function loadNext(button) {
            if (loading) return;
            loading = true;
            document.querySelector('#pagination').setAttribute('aria-busy', 'true');
            await fetch('https://www.facebook.com/api/graphql/').then(r=>r.json());
            loaded++;
            document.querySelector('#comments').insertAdjacentHTML('beforeend',
                (SCROLLING ? '<div style="height:1000px"></div>' : '') +
                '<div role="article"><a href="https://www.facebook.com/groups/123/posts/10/?comment_id=' + (100 + loaded) + '">Comment</a><span>fixture comment</span></div>');
            button.remove();
            document.querySelector('#pagination').removeAttribute('aria-busy');
            loading = false;
        }
        function menu() {
            document.querySelector('#menu').innerHTML =
                '<div role="menuitem" onclick="inclusive()"><span>All comments</span></div>';
        }
        function inclusive() {
            document.querySelector('#sort').textContent = 'All comments';
            document.querySelector('#menu').innerHTML = '';
            document.querySelector('#source').textContent = JSON.stringify(INCLUSIVE_SOURCE);
            if (SCROLLING) {
                const pane = document.querySelector('#pane');
                pane.style.cssText = 'height:200px;overflow:auto';
                document.querySelector('#comments').insertAdjacentHTML('afterbegin', '<div style="height:1000px"></div>');
                pane.onscroll = () => {
                    if (loaded < 2 && pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 100)
                        loadNext(document.createElement('button'));
                };
                return;
            }
            if (AVAILABLE) {
                setTimeout(()=>{
                    const button = document.createElement('button');
                    button.textContent = 'View more comments';
                    button.onclick = ()=>loadNext(button);
                    if (AUTOMATIC) loadNext(button);
                    else document.querySelector('#pagination').append(button);
                }, 1200);
            }
        }""".replace("AVAILABLE", json.dumps(self.available))
            .replace("AUTOMATIC", json.dumps(self.automatic))
            .replace("SCROLLING", json.dumps(self.scrolling))
            .replace("INCLUSIVE_SOURCE", json.dumps(paginated_story()))
        )
        initial = paginated_story()
        rendering = FacebookData.object(
            FacebookData.object(initial["feedback"])["comment_rendering_instance_for_feed_location"]
        )
        rendering["selected_intent"] = {"intent_token": "RANKED_FILTERED_INTENT_V1"}
        route.fulfill(
            content_type="text/html; charset=utf-8",
            body=(
                '<button aria-label="Account">Account</button><main><div role="dialog">'
                + '<a href="https://www.facebook.com/groups/123/posts/10/">Source post</a>'
                + '<div id="sort" role="button" onclick="menu()">Most relevant</div><div id="menu"></div><div id="pane"><div id="comments">'
                + '<div role="article"><a href="https://www.facebook.com/groups/123/posts/10/?comment_id=100">Comment</a>'
                + '<span>fixture comment 100</span></div></div><div id="pagination"></div></div></div></main>'
                + '<script id="source" type="application/json">'
                + json.dumps(initial)
                + "</script><script>"
                + script
                + "</script>"
            ),
        )


class CompleteFacebookFixture:
    """Expose inclusive sorting, incremental deep replies and isolated active-dialog controls."""

    def __init__(self) -> None:
        self.mode: str = "success"
        self.actions: list[str] = []
        self.navigations: int = 0

    def route(self, route: Route) -> None:
        """Serve only source-generated requests and annotate loading while replies arrive."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.facebook.com":
            route.abort()
            return
        if location.path == "/pending-image.gif":
            return
        if location.path == "/api/graphql/":
            action = route.request.post_data or ""
            self.actions.append(action)
            if action == "sort":
                comments = [
                    comment(str(100 + index), str(99 + index) if index else None, index)
                    for index in range(80)
                ]
                data = {"id": "feedback:10", "comments": comments}
            elif action == "text":
                data = {"post_id": "10", "message": {"text": "Complete source post"}}
            else:
                data = {"id": "feedback:10", "comments": [comment("180", "179", 80)]}
            route.fulfill(
                content_type="application/json", body=json.dumps({"data": {"node": data}})
            )
            return
        self.navigations += 1
        if self.mode == "blank-first" and self.navigations == 1:
            route.fulfill(
                content_type="text/html",
                body='<div hidden><main><div role="dialog"></div></main></div>',
            )
            return
        if self.mode == "unavailable":
            route.fulfill(
                content_type="text/html",
                body='<button aria-label="Account">Account</button><main>This content isn\'t available right now</main>',
            )
            return
        if self.mode == "unavailable-dialog":
            route.fulfill(
                content_type="text/html",
                body=(
                    '<button aria-label="Account">Account</button>'
                    + '<main><div role="feed"><div role="article">Background post</div></div></main>'
                    + '<div role="dialog"><div role="dialog">'
                    + "<span>This page isn't available right now</span>"
                    + "<p>This may be because of a technical error. Try reloading this page.</p>"
                    + '<button role="button">Go back</button></div></div>'
                ),
            )
            return
        source: JsonObject = {
            "post_id": "10",
            "permalink_url": "https://www.facebook.com/groups/123/posts/10/",
            "creation_time": 1795820400,
            "message": {"text": "Short"},
            "feedback": {"id": "feedback:10"},
        }
        if self.mode.startswith("source-disabled-notice"):
            source = disabled_notice_story()
            if self.mode.endswith("comment"):
                FacebookData.object(source["feedback"])["comments"] = [comment("101")]
            message = "Request to participate submitted for Fixture group"
            if self.mode.endswith("unicode"):
                message = 'Request to participate submitted for Fixture “Group” "β"'
                feedback = FacebookData.object(source["feedback"])
                feedback["comments_disabled_notice_renderer"] = {
                    "notice_message": {"text": message}
                }
            outside = self.mode.endswith("outside")
            marker = (
                f"<span hidden>{message}</span>"
                if self.mode.endswith("hidden")
                else "" if outside or self.mode.endswith("missing") else f"<span>{message}</span>"
            )
            route.fulfill(
                content_type="text/html; charset=utf-8",
                body=(
                    '<button aria-label="Account">Account</button><main>'
                    + '<div role="dialog"><a href="https://www.facebook.com/groups/123/posts/10/">Source post</a>'
                    + marker
                    + "</div></main>"
                    + (f"<span>{message}</span>" if outside else "")
                    + '<script type="application/json">'
                    + json.dumps(source)
                    + "</script>"
                ),
            )
            return
        if self.mode.startswith("menu-less"):
            empty = self.mode == "menu-less-empty"
            replies = self.mode == "menu-less-replies"
            source = (
                inclusive_empty_story()
                if empty
                else menu_less_reply_story() if replies else menu_less_story()
            )
            route.fulfill(
                content_type="text/html",
                body=(
                    '<button aria-label="Account">Account</button><main><div role="dialog">'
                    + '<a href="https://www.facebook.com/groups/123/posts/10/">Source post</a>'
                    + (
                        "<span>Request to participate submitted for Fixture group</span>"
                        if empty
                        else '<div role="article"><a href="https://www.facebook.com/groups/123/posts/10/?comment_id=100">Comment</a>'
                        + "<span>fixture comment 100</span></div>"
                    )
                    + (
                        "".join(
                            '<div role="article"><a href="https://www.facebook.com/groups/123/posts/10/'
                            + f'?comment_id=100&reply_comment_id={identifier}">Reply</a>'
                            + f"<span>fixture comment {identifier}</span></div>"
                            for identifier in (101, 102)
                        )
                        if replies
                        else ""
                    )
                    + "</div></main>"
                    + '<script type="application/json">'
                    + json.dumps(source)
                    + "</script>"
                ),
            )
            return
        if self.mode.startswith("empty"):
            source["feedback"] = {
                "id": "feedback:10",
                "comment_rendering_instance": {
                    "comments": {"total_count": 1 if self.mode.endswith("positive-total") else 0}
                },
                "comments": [comment("100")] if self.mode.endswith("readable-comment") else [],
            }
            marker = (
                "Example Member turned off commenting for this post."
                if self.mode.startswith("empty-disabled")
                else "No comments yet"
            )
            route.fulfill(
                content_type="text/html",
                body=(
                    '<button aria-label="Account">Account</button><main><div role="dialog"><div role="dialog" aria-modal="true">'
                    + (
                        f"<span hidden>{marker}</span>"
                        if self.mode.endswith("hidden-marker")
                        else (
                            f"<span>{marker}</span>"
                            if not self.mode.endswith(("no-marker", "outside-marker"))
                            else "<span>Discussion loading</span>"
                        )
                    )
                    + "</div></div></main>"
                    + (f"<span>{marker}</span>" if self.mode.endswith("outside-marker") else "")
                    + '<script type="application/json">'
                    + json.dumps(source)
                    + "</script>"
                ),
            )
            return
        script = r"""
            function load(action, button) {
                const dialog = document.querySelector('[role=dialog]:not([hidden])');
                dialog.setAttribute('aria-busy', 'true');
                const pending = action === 'reply' && MODE === 'stalled' ?
                    Promise.resolve() : fetch('/api/graphql/', {method:'POST', body:action}).then(r=>r.text());
                pending.then(()=>setTimeout(()=>{
                    if (action === 'sort') {
                        document.getElementById('sort').textContent = 'All comments';
                        document.querySelector('[role=menu]').remove();
                    } else if (!(action === 'reply' && MODE === 'stalled')) {
                        button.remove();
                        const article = document.createElement('div'); article.setAttribute('role','article');
                        article.textContent = action === 'text' ? 'Complete source post' : 'Loaded reply';
                        dialog.append(article);
                    }
                    if (action === 'reply' && MODE === 'mode-loss') document.getElementById('sort').textContent='Most relevant';
                    dialog.removeAttribute('aria-busy');
                },200));
            }
            function menu() {
                const node = document.createElement('div'); node.setAttribute('role','menu');
                node.innerHTML = '<button role="menuitem" onclick="load(\'sort\',this)"><span>All comments</span></button>' +
                    '<button role="menuitem"><span>Newest</span><span>All comments in chronological order</span></button>';
                document.body.append(node);
            }
        """.replace("MODE", json.dumps(self.mode))
        account_label = "Account, your profile" if self.mode == "background-loading" else "Account"
        asset = '<img src="/pending-image.gif" alt="">' if self.mode == "background-loading" else ""
        notification = (
            '<div role="dialog" aria-label="Notifications" hidden>Notifications</div>'
            if self.mode == "hidden-notification"
            else ""
        )
        route.fulfill(
            content_type="text/html",
            body=(
                f'<html><body>{notification}<button aria-label="{account_label}">Account</button><main>'
                + '<div role="dialog" hidden><button role="button">View 99 replies</button></div>'
                + '<div role="dialog"><div role="dialog" aria-modal="true"><a href="https://www.facebook.com/groups/123/posts/10/">Source post</a>'
                + '<button role="button" id="sort" onclick="menu()"><span>Most relevant</span></button>'
                + '<button role="button" onclick="load(\'text\',this)">See more</button>'
                + '<div role="article"><a href="https://www.facebook.com/groups/123/posts/10/?comment_id=179">Comment</a>'
                + '<button role="button" onclick="load(\'reply\',this)"><span>View 1 reply</span></button></div>'
                + "</div></div></main>"
                + f'<script type="application/json">{json.dumps(source)}</script><script>{script}</script>'
                + f"{asset}</body></html>"
            ),
        )


@pytest.mark.browser
@pytest.mark.parametrize("automatic", [False, True])
def test_facebook_waits_for_source_confirmed_comment_pagination(
    tmp_path: Path, automatic: bool
) -> None:
    """Read the next page even when its control appears after a quiet initial surface."""
    fixture = DelayedPaginationFixture(automatic=automatic)
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(
            tmp_path / "facebook-delayed-pagination", PacingPolicy("fast")
        ) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(30)
            with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                result = DiscussionTraversal(adapter, deadline, lambda: None).collect(
                    target.post_url("10")
                )
            assert [item.id for item in result.items] == ["10", "100", "101"]
            assert fixture.requests == 1
            assert result.expansions == (0 if automatic else 1)


@pytest.mark.browser
def test_facebook_scrolls_pending_comment_pages_inside_the_active_pane(tmp_path: Path) -> None:
    """Drain multiple lazy pages in a nested pane without a continuation button."""
    fixture = DelayedPaginationFixture(scrolling=True)
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(
            tmp_path / "facebook-scroll-pagination", PacingPolicy("fast")
        ) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(25)
            with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                result = DiscussionTraversal(adapter, deadline, lambda: None).collect(
                    target.post_url("10")
                )
                assert not adapter.data.pending_comment_pages
            assert [item.id for item in result.items] == ["10", "100", "101", "102"]
            assert fixture.requests == 2
            assert result.expansions == 0
            assert browser.evaluate("scrollY") == 0


@pytest.mark.browser
def test_facebook_pending_pagination_cannot_finish_without_a_control(tmp_path: Path) -> None:
    """Fail incomplete source work when the next-page control never becomes available."""
    fixture = DelayedPaginationFixture(available=False)
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(
            tmp_path / "facebook-missing-pagination", PacingPolicy("fast")
        ) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(3)
            with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                with pytest.raises((AudreError, BrowserTimeout)):
                    DiscussionTraversal(adapter, deadline, lambda: None).collect(
                        target.post_url("10")
                    )
            assert fixture.requests == 0


@pytest.mark.browser
@pytest.mark.parametrize("change", ["insert", "remove", "relabel", "busy", "ambiguous"])
def test_facebook_expansion_keeps_its_source_identity_during_pacing(
    tmp_path: Path, change: str
) -> None:
    """Revalidate changed, retired, loading, or ambiguous controls after a pacing break."""

    def wait(seconds: float) -> bool:
        """Mutate the source during the scheduled sustained-work break."""
        if seconds >= 10:
            browser.owned_page().evaluate(
                """change => {
                    const section = document.querySelector('section');
                    if (change === 'insert' || change === 'ambiguous') {
                        const extra = section.cloneNode(true);
                        if (change === 'insert') extra.querySelector('a').href =
                            'https://www.facebook.com/groups/123/posts/10/?comment_id=300';
                        extra.querySelector('button').setAttribute('onclick', "document.body.dataset.clicked='300'");
                        document.querySelector('main').prepend(extra);
                    } else if (change === 'remove') section.querySelector('button').remove();
                    else if (change === 'relabel') section.querySelector('button').textContent = 'View 2 replies';
                    else document.querySelector('main').setAttribute('aria-busy', 'true');
                }""",
                change,
            )
        return False

    pacing = PacingPolicy("human", waiter=wait)
    pacing.actions = 49
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "changing-controls", pacing) as browser:
            browser.owned_page().set_content(
                "<main>"
                + "".join(
                    '<section><div role="article"><a href="https://www.facebook.com/'
                    + f'groups/123/posts/10/?comment_id={identifier}">Comment</a></div>'
                    + f"<div><button onclick=\"document.body.dataset.clicked='{identifier}'\">View 1 reply</button></div></section>"
                    for identifier in (100, 200)
                )
                + "</main>"
            )
            adapter = FacebookDiscussion(
                browser,
                Facebook(),
                FacebookTarget("https://www.facebook.com/groups/123/"),
                "10",
                TargetDeadline(30),
            )
            control = adapter.dom.read().controls[0]
            assert control.token == "100:view 1 reply"
            if change == "ambiguous":
                with pytest.raises(AudreError, match="ambiguous source identity"):
                    adapter.expand(control)
            else:
                adapter.expand(control)
            assert browser.evaluate("() => document.body.dataset.clicked") == (
                "100" if change == "insert" else None
            )
            if change in {"relabel", "busy"}:
                browser.owned_page().evaluate(
                    "document.querySelector('main').removeAttribute('aria-busy')"
                )
                adapter.expand(adapter.dom.read().controls[0])
                assert browser.evaluate("() => document.body.dataset.clicked") == "100"


@pytest.mark.browser
def test_facebook_sibling_reply_controls_use_their_own_comment_identity(tmp_path: Path) -> None:
    """Resolve identical reply labels outside articles and reject an unscoped shared wrapper."""
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-controls", PacingPolicy("fast")) as browser:
            browser.owned_page().set_content(
                "<main><button>See more</button>"
                + "".join(
                    '<section><div><div role="article"><a href="https://www.facebook.com/'
                    + f'groups/123/posts/10/?comment_id={identifier}">Comment</a></div></div>'
                    + '<div><button onclick="this.remove()">View 1 reply</button></div></section>'
                    for identifier in (100, 200)
                )
                + "</main>"
            )
            dom = DiscussionDOM(browser, FacebookDiscussion.roots, TargetDeadline(30))
            first = dom.read()
            assert [control.token for control in first.controls] == [
                "post:see more",
                "100:view 1 reply",
                "200:view 1 reply",
            ]
            browser.click(first.controls[1].selector)
            assert [control.token for control in dom.read().controls] == [
                "post:see more",
                "200:view 1 reply",
            ]
            browser.owned_page().evaluate("""() => {
                    const section = document.querySelectorAll('section')[1];
                    const extra = section.querySelector('[role=article]').cloneNode(true);
                    extra.querySelector('a').href += '&reply_comment_id=201';
                    section.firstElementChild.append(extra);
                }""")
            with pytest.raises(BrowserError, match="Ambiguous reply control identity"):
                dom.read()


@pytest.mark.browser
@pytest.mark.parametrize("owner", [100, 200])
def test_facebook_expanded_reply_list_retains_its_sibling_owner(tmp_path: Path, owner: int) -> None:
    """Keep a reply control bound to its owner as sibling reply articles accumulate."""
    owner_query = f"comment_id=100&reply_comment_id={owner}" if owner != 100 else "comment_id=100"
    prefix = "https://www.facebook.com/groups/123/posts/10/?"
    with BrowserWorker() as worker:
        with worker.session(
            tmp_path / "facebook-expanded-controls", PacingPolicy("fast")
        ) as browser:
            browser.owned_page().set_content(
                '<main><section><div role="article">'
                + f'<a href="{prefix}{owner_query}">Owner</a></div><div id="replies">'
                + "".join(
                    f'<div role="article"><a href="{prefix}comment_id=100&reply_comment_id={identifier}">Reply</a></div>'
                    for identifier in (201,)
                )
                + '<div><button id="more">View 13 replies</button></div></div></section></main>'
            )
            dom = DiscussionDOM(browser, FacebookDiscussion.roots, TargetDeadline(30))
            assert [control.token for control in dom.read().controls] == [
                f"{owner}:view 13 replies"
            ]
            for identifier in (202, 203):
                browser.owned_page().evaluate(
                    """identifier => {
                        const replies = document.querySelector('#replies');
                        const extra = replies.querySelector('[role=article]').cloneNode(true);
                        const url = new URL(extra.querySelector('a').href);
                        url.searchParams.set('reply_comment_id', String(identifier));
                        extra.querySelector('a').href = url.href;
                        replies.prepend(extra);
                    }""",
                    identifier,
                )
                assert [control.token for control in dom.read().controls] == [
                    f"{owner}:view 13 replies"
                ]
            browser.owned_page().locator("#more").evaluate("e => e.remove()")
            assert dom.read().controls == []


@pytest.mark.browser
@pytest.mark.parametrize(
    "variant",
    [
        "mixed_threads",
        "different_owner_thread",
        "multiple_owners",
        "missing_owner",
        "unidentified_reply",
    ],
)
def test_facebook_expanded_reply_list_rejects_unverified_owners(
    tmp_path: Path, variant: str
) -> None:
    """Reject partial or conflicting permalink proof instead of choosing a sibling article."""
    prefix = "https://www.facebook.com/groups/123/posts/10/?"
    owner_query = (
        "comment_id=999&reply_comment_id=200"
        if variant == "different_owner_thread"
        else "comment_id=100&reply_comment_id=200"
    )
    if variant == "missing_owner":
        owner_query = ""
    second_query = (
        "comment_id=999&reply_comment_id=202"
        if variant == "mixed_threads"
        else "comment_id=100&reply_comment_id=202"
    )
    if variant == "unidentified_reply":
        second_query = "comment_id=100"
    extra = (
        f'<div role="article"><a href="{prefix}comment_id=100&reply_comment_id=250">Other owner</a></div>'
        if variant == "multiple_owners"
        else ""
    )
    with BrowserWorker() as worker:
        with worker.session(
            tmp_path / "facebook-unverified-controls", PacingPolicy("fast")
        ) as browser:
            browser.owned_page().set_content(
                f'<main><section><div role="article"><a href="{prefix}{owner_query}">Owner</a></div>{extra}'
                + f'<div><div role="article"><a href="{prefix}comment_id=100&reply_comment_id=201">Reply</a></div>'
                + f'<div role="article"><a href="{prefix}{second_query}">Reply</a></div>'
                + "<div><button>View 13 replies</button></div></div></section></main>"
            )
            dom = DiscussionDOM(browser, FacebookDiscussion.roots, TargetDeadline(30))
            with pytest.raises(BrowserError, match="Ambiguous reply control identity"):
                dom.read()


@pytest.mark.browser
@pytest.mark.parametrize(
    "mode", ["success", "background-loading", "hidden-notification", "blank-first"]
)
def test_complete_facebook_discussion_uses_all_comments_and_captures_deep_replies(
    tmp_path: Path,
    mode: str,
) -> None:
    """Switch modes, expand complete source text and retrieve a reply to the 80th ancestor."""
    fixture = CompleteFacebookFixture()
    fixture.mode = mode
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook", PacingPolicy("fast")) as browser:
            browser.owned_page().context.route("**/*", fixture.route)
            deadline = TargetDeadline(120)
            adapters: list[FacebookDiscussion] = []

            def read(page: CollectionBrowserOperations) -> DiscussionResult:
                with FacebookDiscussion(page, Facebook(), target, "10", deadline) as current:
                    adapters.append(current)
                    return DiscussionTraversal(current, deadline, lambda: None).collect(
                        target.post_url("10")
                    )

            result = ReadRecovery(
                browser,
                deadline,
                lambda: None,
                lambda event: None,
                site="facebook",
                target=target.url,
                source_id="10",
            ).run(read)
            adapter = adapters[-1]
            assert result.pages == 1 and result.expansions == 2
            assert len(result.items) == 82
            assert result.items[0].payload["content"] == "Complete source post"
            last = result.items[-1]
            assert last.id == "180" and last.parent is not None and last.parent.id == "179"
            assert last.root is not None and last.root.id == "10"
            assert fixture.actions == ["sort", "text", "reply"]
            assert fixture.navigations == (2 if mode == "blank-first" else 1)
            browser.owned_page().evaluate(
                "document.body.insertAdjacentHTML('beforeend','<div role=dialog>Unrelated dialog</div>')"
            )
            with pytest.raises(AudreError, match="ambiguous"):
                adapter.scope()
            browser.owned_page().evaluate("document.body.lastElementChild.remove()")
            if mode == "background-loading":
                assert browser.evaluate("document.readyState") == "interactive"
                assert Facebook().authenticated(browser)


@pytest.mark.browser
def test_facebook_unavailable_dialog_excludes_current_discussion(tmp_path: Path) -> None:
    """A foreground post error remains an exclusion when an unrelated feed is behind it."""
    fixture = CompleteFacebookFixture()
    fixture.mode = "unavailable-dialog"
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(
            tmp_path / "facebook-unavailable-dialog", PacingPolicy("fast")
        ) as browser:
            browser.owned_page().route("**/*", fixture.route)
            with FacebookDiscussion(
                browser, Facebook(), target, "10", TargetDeadline(30)
            ) as adapter:
                browser.navigate(target.post_url("10"))
                with pytest.raises(IndividualUnavailable) as error:
                    adapter.ready()
                assert error.value.post_id == "10"
                assert error.value.reason == "unavailable"


@pytest.mark.browser
def test_facebook_unavailable_dialog_preserves_other_visible_discussions(tmp_path: Path) -> None:
    """Hidden, background and quoted error text cannot exclude the active source post."""
    fixture = CompleteFacebookFixture()
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    message = "This page isn't available right now"
    cases = [
        '<div role="dialog" hidden>'
        + message
        + '</div><main><div role="article">Post</div></main>',
        '<main><div role="feed">'
        + message
        + "</div></main>"
        + '<div role="dialog"><div role="article">Active post</div></div>',
        '<main><div role="dialog"><div role="article">' + message + "</div></div></main>",
        '<main><div role="article">Post</div></main><div role="dialog">'
        + message
        + '</div><div role="dialog">Another dialog</div>',
    ]
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-error-scope", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            with FacebookDiscussion(
                browser, Facebook(), target, "10", TargetDeadline(30)
            ) as adapter:
                browser.navigate(target.post_url("10"))
                for body in cases:
                    browser.owned_page().set_content(
                        '<button aria-label="Account">Account</button>' + body
                    )
                    adapter.ready()


@pytest.mark.browser
@pytest.mark.parametrize(
    ("selector", "markup", "accepted"),
    [
        (
            '[role="article"]',
            '<span dir="auto"><div dir="auto">'
            + '<a href="https://www.facebook.com/groups/123/posts/20/">Referenced post</a>'
            + "</div></span>",
            True,
        ),
        (
            '[role="article"]',
            '<a href="https://www.facebook.com/groups/123/posts/20/?comment_id=200">'
            + "Other comment permalink</a>",
            False,
        ),
        (
            '[role="dialog"]',
            '<span dir="auto"><a href="https://www.facebook.com/groups/123/posts/20/">'
            + "Other source post</a></span>",
            False,
        ),
    ],
)
def test_facebook_discussion_distinguishes_comment_prose_from_source_links(
    tmp_path: Path, selector: str, markup: str, accepted: bool
) -> None:
    """Allow a comment's cross-reference while rejecting foreign discussion permalinks."""
    fixture = CompleteFacebookFixture()
    fixture.mode = "menu-less"
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-comment-link", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(30)
            with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                adapter.open(target.post_url("10"))
                browser.owned_page().evaluate(
                    "([selector, markup]) => document.querySelector(selector)"
                    + ".insertAdjacentHTML('beforeend', markup)",
                    [selector, markup],
                )
                if accepted:
                    snapshot = adapter.read()
                    assert snapshot.post_id == "10" and snapshot.inclusive and snapshot.settled
                    assert snapshot.identities == ["10", "100"]
                    assert [item.id for item in adapter.items()] == ["10", "100"]
                else:
                    with pytest.raises(AudreError, match="another source discussion"):
                        adapter.read()


@pytest.mark.browser
def test_facebook_menu_less_discussion_retains_comment_despite_zero_summary(tmp_path: Path) -> None:
    """A terminal menu-less source must retain its supplied comment despite stale zero totals."""
    fixture = CompleteFacebookFixture()
    fixture.mode = "menu-less"
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-menu-less", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(30)
            with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                result = DiscussionTraversal(adapter, deadline, lambda: None).collect(
                    target.post_url("10")
                )
                assert [(item.id, item.kind) for item in result.items] == [
                    ("10", "post"),
                    ("100", "comment"),
                ]
                assert result.items[1].payload["content"] == "fixture comment 100"
                assert result.items[1].parent is not None
                assert result.items[1].parent.key == ("post", "10")
                assert result.expansions == 0
                assert fixture.actions == []


@pytest.mark.browser
def test_facebook_menu_less_discussion_retains_complete_nested_replies(tmp_path: Path) -> None:
    """Complete the observed absent-sorter case through source-proven reply coverage."""
    fixture = CompleteFacebookFixture()
    fixture.mode = "menu-less-replies"
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(
            tmp_path / "facebook-menu-less-replies", PacingPolicy("fast")
        ) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(30)
            with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                result = DiscussionTraversal(adapter, deadline, lambda: None).collect(
                    target.post_url("10")
                )
                assert [(item.id, item.kind) for item in result.items] == [
                    ("10", "post"),
                    ("100", "comment"),
                    ("101", "reply"),
                    ("102", "reply"),
                ]
                assert result.items[2].parent is not None
                assert result.items[2].parent.id == "100"
                assert result.items[3].parent is not None
                assert result.items[3].parent.id == "101"
                assert result.expansions == 0
                assert fixture.actions == []


@pytest.mark.browser
def test_facebook_source_disabled_notice_proves_empty_only_inside_active_discussion(
    tmp_path: Path,
) -> None:
    """Keep filtered connections incomplete while accepting independently verified empty posts."""
    fixture = CompleteFacebookFixture()
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-disabled-notice", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            for suffix in ("", "-unicode", "-hidden", "-outside", "-missing", "-comment"):
                fixture.mode = f"source-disabled-notice{suffix}"
                deadline = TargetDeadline(30)
                with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                    traversal = DiscussionTraversal(adapter, deadline, lambda: None)
                    if suffix in {"", "-unicode"}:
                        result = traversal.collect(target.post_url("10"))
                        assert [(item.id, item.kind) for item in result.items] == [("10", "post")]
                        assert result.expansions == 0
                    else:
                        browser.navigate(target.post_url("10"))
                        adapter.page.read(adapter.responses)
                        with pytest.raises(AudreError, match="inclusive comment mode"):
                            traversal.snapshot()
                    assert not adapter.data.terminal_comments("10")


@pytest.mark.browser
def test_facebook_inclusive_empty_discussion_completes_without_sorter_or_empty_marker(
    tmp_path: Path,
) -> None:
    """Use complete empty source evidence when a participation notice replaces comment controls."""
    fixture = CompleteFacebookFixture()
    fixture.mode = "menu-less-empty"
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-inclusive-empty", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            deadline = TargetDeadline(30)
            with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                result = DiscussionTraversal(adapter, deadline, lambda: None).collect(
                    target.post_url("10")
                )
                assert [(item.id, item.kind) for item in result.items] == [("10", "post")]
                assert result.items[0].payload["content"] == "Fixture post"
                assert result.expansions == 0
                assert fixture.actions == []


@pytest.mark.browser
@pytest.mark.parametrize("marker", ["empty", "empty-disabled"])
def test_facebook_empty_discussion_requires_scoped_zero_and_visible_marker(
    tmp_path: Path, marker: str
) -> None:
    """An empty source can finish without a sort menu; conflicting or missing proof cannot."""
    fixture = CompleteFacebookFixture()
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook-empty", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            for mode in (
                marker,
                f"{marker}-positive-total",
                f"{marker}-readable-comment",
                f"{marker}-no-marker",
                f"{marker}-hidden-marker",
                f"{marker}-outside-marker",
            ):
                fixture.mode = mode
                deadline = TargetDeadline(30)
                with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                    traversal = DiscussionTraversal(adapter, deadline, lambda: None)
                    if mode == marker:
                        result = traversal.collect(target.post_url("10"))
                        assert [item.id for item in result.items] == ["10"]
                        assert result.expansions == 0
                    else:
                        browser.navigate(target.post_url("10"))
                        adapter.page.read(adapter.responses)
                        with pytest.raises(AudreError, match="inclusive comment mode"):
                            traversal.snapshot()


@pytest.mark.browser
def test_facebook_discussion_distinguishes_stall_mode_loss_and_individual_unavailability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """None of the failure cases return a partial completed discussion."""
    fixture = CompleteFacebookFixture()
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook", PacingPolicy("fast")) as browser:
            browser.owned_page().route("**/*", fixture.route)
            for mode, message in [
                ("stalled", "three completed loads"),
                ("mode-loss", "inclusive comment mode"),
            ]:
                fixture.mode = mode
                deadline = TargetDeadline(120)
                with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                    with pytest.raises(AudreError, match=message):
                        DiscussionTraversal(adapter, deadline, lambda: None).collect(
                            target.post_url("10")
                        )
            fixture.mode = "unavailable"
            deadline = TargetDeadline(120)
            with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                with pytest.raises(IndividualUnavailable) as error:
                    DiscussionTraversal(adapter, deadline, lambda: None).collect(
                        target.post_url("10")
                    )
            assert error.value.post_id == "10" and error.value.reason == "unavailable"
            for path in ("/login/", "/checkpoint/"):
                browser.navigate("https://www.facebook.com" + path)
                with pytest.raises(AuthenticationRequired):
                    FacebookDiscussion(
                        browser, Facebook(), target, "10", TargetDeadline(30)
                    ).ready()
            fixture.mode = "success"
            capture = browser.capture_responses

            def limited_capture(
                endpoint: str, *, max_bytes: int = 16_777_216
            ) -> AbstractContextManager[ResponseMessages]:
                """Exercise actual browser response overflow with a small controlled byte allowance."""
                del max_bytes
                return capture(endpoint, max_bytes=256)

            with monkeypatch.context() as patch:
                patch.setattr(browser, "capture_responses", limited_capture)
                deadline = TargetDeadline(120)
                with FacebookDiscussion(browser, Facebook(), target, "10", deadline) as adapter:
                    with pytest.raises(AudreError, match="response budget exceeded"):
                        DiscussionTraversal(adapter, deadline, lambda: None).collect(
                            target.post_url("10")
                        )
