"""Exercise Facebook feed mode verification and scrolling through actual headless browser capture."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Route, TimeoutError as BrowserTimeout

from audre.browser.pacing import PacingPolicy
from audre.browser.session import BrowserSession, BrowserWorker
from audre.domain.errors import AudreError
from audre.sites.facebook import Facebook
from audre.sites.facebook_data import FacebookTarget
from audre.sites.facebook_feed_browser import FacebookFeedBrowser
from audre.sites.facebook_feeds import FacebookFeedBatch, FacebookFeedMode
from audre.sites.traversal import TargetDeadline
from .test_facebook_feeds import FacebookFeedPackets
from audre.domain.interfaces import ResponseMessages


@pytest.mark.browser
@pytest.mark.parametrize(("failures", "read_retries", "restarts"), [(1, 1, 0), (3, 2, 1)])
def test_feed_recovery_rebuilds_capture_and_keeps_following_response_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failures: int,
    read_retries: int,
    restarts: int,
) -> None:
    """Replace failed pages or browsers and continue capturing source pagination."""
    fixture = FacebookFeedFixture()
    launch = BrowserSession.launch
    read_open = FacebookFeedBrowser.read_open
    calls = 0
    captures: list[ResponseMessages] = []

    def routed_launch(session: BrowserSession) -> None:
        launch(session)
        session.owned_page().context.route("**/*", fixture.route)
        session.owned_page().set_viewport_size({"width": 1280, "height": 720})

    def read(feed: FacebookFeedBrowser, mode: FacebookFeedMode) -> FacebookFeedBatch:
        nonlocal calls
        calls += 1
        result = read_open(feed, mode)
        assert feed.responses is not None
        captures.append(feed.responses)
        if calls <= failures:
            raise BrowserTimeout("incomplete source page")
        return result

    monkeypatch.setattr(BrowserSession, "launch", routed_launch)
    monkeypatch.setattr(FacebookFeedBrowser, "read_open", read)
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    deadline = TargetDeadline(120)
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "restart-feed", PacingPolicy("fast")) as browser:
            original = browser.owned_page()
            with FacebookFeedBrowser(browser, Facebook(), target, deadline) as feed:
                assert feed.open("CHRONOLOGICAL").entries[0].source_identity == "10"
                assert original.is_closed()
                if restarts:
                    assert browser.owned_page().context is not original.context
                else:
                    assert browser.owned_page().context is original.context
                assert deadline.read_retries == read_retries
                assert deadline.browser_restarts == restarts
                assert len({id(capture) for capture in captures}) == failures + 1
                assert all(capture.drain() == [] for capture in captures[:-1])
                batch = feed.read()
                for _ in range(4):
                    feed.advance()
                    batch = feed.read()
                    if batch.cursor == "second":
                        break
                assert [entry.source_identity for entry in batch.entries] == ["20"]
                assert fixture.responses == 1
            assert not browser.response_captures


class FacebookFeedFixture:
    """Supply source-selected mode, source stream continuations and explicit terminal UI states."""

    def __init__(self) -> None:
        self.condition: str = "normal"
        self.responses: int = 0
        self.navigations: int = 0

    def route(self, route: Route) -> None:
        """Fulfill browser-generated requests locally without independent service calls."""
        location = urlsplit(route.request.url)
        if location.hostname != "www.facebook.com":
            route.abort()
            return
        packets = FacebookFeedPackets()
        if location.path == "/api/graphql/":
            self.responses += 1
            source = [packets.base(packets.story("20", 1795000000)), packets.info("second")]
            route.fulfill(
                content_type="application/json", body="\n".join(json.dumps(item) for item in source)
            )
            return
        self.navigations += 1
        if self.condition == "blank-first" and self.navigations == 1:
            route.fulfill(
                content_type="text/html",
                body='<div hidden><main><div role="feed"></div></main></div>',
            )
            return
        requested = parse_qs(location.query).get("sorting_setting", [""])[0]
        mode = "RECENT_ACTIVITY" if requested == "RECENT_ACTIVITY" else "CHRONOLOGICAL"
        header = packets.header(mode)
        if self.condition == "wrong-mode":
            header["title"] = {"text": "Top posts"}
        source = [packets.base(header)]
        if self.condition != "empty":
            source.append(packets.edge(1, packets.story("10")))
        source.append(packets.info("first", self.condition not in {"empty", "truncated"}))
        scripts = "".join(
            f'<script type="application/json">{json.dumps(item)}</script>' for item in source
        )
        content = "No posts yet" if self.condition == "empty" else "Source post"
        effect = """
            let requested = false;
            addEventListener('scroll',()=>{
                if (requested || scrollY + innerHeight < document.documentElement.scrollHeight - 50) return;
                requested = true;
                fetch('/api/graphql/',{method:'POST',body:'next'}).then(r=>r.text()).then(()=>{
                    const article=document.createElement('article');article.setAttribute('role','article');
                    article.textContent='Next source post';document.querySelector('[role=feed]').append(article);
                });
            });
        """
        route.fulfill(
            content_type="text/html",
            body=(
                '<html><body><button aria-label="Account, your profile">Account</button>'
                + f'<main><div role="feed"><p>{content}</p><div style="height:2200px"></div></div></main>'
                + f"{scripts}<script>{effect}</script></body></html>"
            ),
        )


@pytest.mark.browser
@pytest.mark.parametrize("condition", ["normal", "blank-first"])
def test_facebook_feed_browser_verifies_both_modes_and_captures_scrolled_source_pages(
    tmp_path: Path,
    condition: str,
) -> None:
    """The normal UI drives source pagination; selected query parameters cannot substitute for source mode."""
    fixture = FacebookFeedFixture()
    fixture.condition = condition
    target = FacebookTarget("https://www.facebook.com/groups/123/")
    with BrowserWorker() as worker:
        with worker.session(tmp_path / "facebook", PacingPolicy("fast")) as browser:
            browser.owned_page().set_viewport_size({"width": 1280, "height": 720})
            browser.owned_page().context.route("**/*", fixture.route)
            with FacebookFeedBrowser(browser, Facebook(), target, TargetDeadline(120)) as feeds:
                initial = feeds.open("CHRONOLOGICAL")
                assert fixture.navigations == (2 if condition == "blank-first" else 1)
                assert [entry.source_identity for entry in initial.entries] == ["10"]
                assert initial.cursor == "first" and not feeds.true_end
                second = initial
                for _ in range(4):
                    feeds.advance()
                    second = feeds.read()
                    if second.cursor != initial.cursor:
                        break
                assert [entry.source_identity for entry in second.entries] == ["20"]
                assert second.cursor == "second" and fixture.responses == 1
                assert feeds.open("RECENT_ACTIVITY").entries[0].source_identity == "10"
                fixture.condition = "empty"
                assert feeds.open("CHRONOLOGICAL").entries == [] and feeds.true_end
                fixture.condition = "truncated"
                assert not feeds.open("CHRONOLOGICAL").has_next_page and not feeds.true_end
                with pytest.raises(AudreError, match="before verified coverage"):
                    feeds.advance()
                fixture.condition = "wrong-mode"
                with pytest.raises(AudreError, match="sorting mode"):
                    feeds.open("CHRONOLOGICAL")
