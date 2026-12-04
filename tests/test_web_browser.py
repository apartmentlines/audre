"""Verify the local reader with JavaScript disabled and capture reviewable layouts."""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Page, expect, sync_playwright
import pytest

from audre.storage.database import Database
from .web_support import ReaderServer, WebShowcase
from datetime import timedelta
from .test_retrieval_tracking import NOW, TrackingFixture

pytestmark = pytest.mark.browser


def test_target_browsing_history_and_mobile_layout(
    showcase: tuple[WebShowcase, ReaderServer], page: Page, tmp_path: Path
) -> None:
    """Follow target names, inspect exact history and navigate to scoped records without JavaScript."""
    data, server = showcase
    fixture = TrackingFixture(data.data.database, entity="communities")
    for hours, count in ((0, 100), (1, None), (2, 110)):
        collection = fixture.collection(run_start=NOW + timedelta(hours=hours), empty=True)
        collection.completion.metadata.name = "Neighborhood community"
        collection.completion.metadata.description = (
            "A place for neighbors to share ideas.\nEveryone is welcome."
        )
        collection.completion.metadata.member_count = count
        fixture.publish(collection)
    page.goto(f"{server.origin}/entities/communities/targets")
    page.get_by_label("Find a target", exact=True).fill("Neighborhood")
    page.get_by_role("button", name="Find targets", exact=True).click()
    page.get_by_role("link", name="Neighborhood community", exact=True).click()
    expect(page.get_by_role("heading", name="Subscribers over time", exact=True)).to_be_visible()
    expect(page.locator(".chart-series polyline")).to_have_count(2)
    page.get_by_text("Membership observations", exact=True).click()
    assert page.locator("tbody td").all_text_contents() == ["110", "Not available", "100"]
    artifacts = Path(os.environ.get("AUDRE_WEB_ARTIFACT_DIR", str(tmp_path / "screenshots")))
    artifacts.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(artifacts / "target-desktop.png"), full_page=True)
    page.set_viewport_size({"width": 375, "height": 900})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(artifacts / "target-mobile.png"), full_page=True)
    page.get_by_role("link", name="View records", exact=True).click()
    expect(
        page.get_by_role("link", name="About Neighborhood community", exact=True)
    ).to_be_visible()
    expect(page.get_by_role("combobox", name="Target", exact=True)).to_have_value(
        fixture.scope.target
    )
    page.get_by_role("navigation", name="Entity sections").get_by_role(
        "link", name="Targets", exact=True
    ).click()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(artifacts / "targets-mobile.png"), full_page=True)


@pytest.fixture
def showcase(database: Database) -> Iterator[tuple[WebShowcase, ReaderServer]]:
    """Use local committed fixtures with a real HTTP listener and no external services."""
    data = WebShowcase(database)
    server = ReaderServer(data.app)
    server.start()
    try:
        yield data, server
    finally:
        server.close()


@pytest.fixture(scope="session")
def web_chromium_executable() -> str:
    """Locate installed Chromium before function-scoped XDG cache isolation."""
    with sync_playwright() as playwright:
        playwright.request.new_context().dispose()
        return playwright.chromium.executable_path


@pytest.fixture
def page(web_chromium_executable: str) -> Iterator[Page]:
    """Run required interactions headlessly with JavaScript unavailable to the application."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=web_chromium_executable, headless=True)
        context = browser.new_context(
            java_script_enabled=False, viewport={"width": 1280, "height": 900}
        )
        page = context.new_page()
        try:
            yield page
        finally:
            context.close()
            browser.close()


def test_javascript_disabled_filters_focus_disclosures_and_refresh(
    showcase: tuple[WebShowcase, ReaderServer], page: Page
) -> None:
    """Navigate actual links/forms through focus, native details, stale data and source tabs."""
    data, server = showcase
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.goto(
        f"{server.origin}/entities/discussion?view=chronological&order=asc&page_size=1&since=2026-01-10&until=2026-01-11"
    )
    expect(page.locator("article")).to_have_count(1)
    page.get_by_role("link", name="View full thread", exact=True).click()
    expect(page.locator("#record-2")).to_be_visible()
    expect(page.get_by_text("Focused record", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="All collected records in this thread")).to_be_visible()
    group = page.locator(".reply-group > summary").first
    group.click()
    expect(page.locator("#record-2")).not_to_be_visible()
    expect(page.locator("#record-1")).to_be_visible()
    group.focus()
    page.keyboard.press("Space")
    expect(page.locator("#record-2")).to_be_visible()
    page.locator("#record-2 summary").filter(has_text="Raw data & metadata").click()
    expect(page.locator("#record-2 pre").last).to_be_visible()
    page.get_by_role("link", name="Back to filtered records", exact=False).click()
    expect(page.get_by_label("From (inclusive) · UTC", exact=True)).to_have_value("2026-01-10")
    page.get_by_role("spinbutton", name="Page size", exact=True).fill("2")
    page.get_by_role("button", name="Apply filters").click()
    expect(page.locator("article")).to_have_count(2)
    page.get_by_role("link", name="Next records").click()
    expect(page.locator("article").first).to_have_attribute("id", "record-4")
    next_url = page.locator('a[rel="next"]').get_attribute("href")
    assert next_url is not None
    data.data.publish([data.data.record("community")])
    response = page.goto(server.origin + next_url)
    assert response is not None and response.status == 409
    expect(page.get_by_role("alert")).to_contain_text("Data changed while browsing")
    page.get_by_role("link", name="First / refresh").click()
    expect(page.locator("article")).to_have_count(2)
    for entity, text in [
        ("reddit_subreddits", "Weekend project ideas"),
        ("linkedin_updates", "A new chapter"),
        ("empty", "No matching records"),
        ("measurements", "Collected fields"),
        ("field_notes", "Collected fields"),
    ]:
        page.goto(f"{server.origin}/entities/{entity}")
        expect(page.get_by_text(text, exact=False).first).to_be_visible()
    assert all(urlsplit(url).netloc == urlsplit(server.origin).netloc for url in requests)


def test_desktop_mobile_keyboard_and_deep_layout(
    showcase: tuple[WebShowcase, ReaderServer], page: Page, tmp_path: Path
) -> None:
    """Capture representative images and verify readable responsive bounds and keyboard focus."""
    data, server = showcase
    artifacts = Path(os.environ.get("AUDRE_WEB_ARTIFACT_DIR", str(tmp_path / "screenshots")))
    artifacts.mkdir(parents=True, exist_ok=True)
    page.goto(
        f"{server.origin}/entities/discussion?view=chronological&page_size=3&until=2026-01-10T01:00:00Z"
    )
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="Skip to content")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("main")).to_be_focused()
    page.locator("h1").click()
    expect(page.get_by_label("Before (exclusive) · UTC", exact=True)).to_have_value(
        "2026-01-10T01:00:00Z"
    )
    page.get_by_role("button", name="Apply filters").click()
    expect(page.get_by_label("Before (exclusive) · UTC", exact=True)).to_have_value(
        "2026-01-10T01:00:00Z"
    )
    page.screenshot(path=str(artifacts / "browse-desktop.png"), full_page=True)
    page.set_viewport_size({"width": 375, "height": 900})
    page.screenshot(path=str(artifacts / "browse-mobile.png"), full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.goto(
        f"{server.origin}/entities/discussion/threads/{data.deep_id}?focus={data.deep_id}&page_size=1"
    )
    expect(page.locator(f"#record-{data.deep_id}")).to_be_visible()
    expect(page.get_by_text("Depth 12", exact=False)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(artifacts / "thread-mobile.png"), full_page=True)
    page.goto(f"{server.origin}/entities/empty")
    page.screenshot(path=str(artifacts / "empty-mobile.png"), full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_analytics_charts_tables_filters_and_mobile(
    showcase: tuple[WebShowcase, ReaderServer],
    page: Page,
    tmp_path: Path,
) -> None:
    """Verify fixed numerical chart/table agreement and ordinary navigation without JavaScript."""
    _, server = showcase
    artifacts = Path(os.environ.get("AUDRE_WEB_ARTIFACT_DIR", str(tmp_path / "screenshots")))
    artifacts.mkdir(parents=True, exist_ok=True)
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.goto(f"{server.origin}/entities/discussion?target=one&since=2026-01-09&until=2026-01-11")
    page.get_by_role("navigation", name="Entity sections").get_by_role(
        "link", name="Analytics", exact=True
    ).click()
    expect(page.get_by_role("heading", name="Source posted over time")).to_be_visible()
    page.get_by_text("Activity data table", exact=True).click()
    rows = page.locator("#activity-table tbody tr")
    assert [row.locator("td").all_text_contents()[1:] for row in rows.all()] == [
        ["1", "1", "0", "0"],
        ["73", "1", "72", "0"],
    ]
    points = page.locator(".chart-series.records polyline").get_attribute("points")
    assert points is not None
    assert [[float(value) for value in pair.split(",")] for pair in points.split()] == [
        [64.0, 207.7],
        [600.0, 42.0],
    ]
    page.get_by_text("Discussion-size data table", exact=True).click()
    assert page.locator("#distribution-table tbody td").all_text_contents() == [
        "0",
        "0",
        "1",
        "1",
        "0",
    ]
    assert page.locator(".distribution-chart rect").evaluate_all(
        "nodes => nodes.map(node => Number(node.getAttribute('width')))"
    ) == [0, 0, 410, 410, 0]
    expect(page.get_by_text("36.0", exact=True)).to_have_count(2)
    page.get_by_text("Activity data table", exact=True).click()
    page.get_by_text("Discussion-size data table", exact=True).click()
    page.screenshot(path=str(artifacts / "analytics-desktop.png"), full_page=True)
    page.set_viewport_size({"width": 375, "height": 900})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(artifacts / "analytics-mobile.png"), full_page=True)
    page.get_by_text("Activity data table", exact=True).click()
    expect(page.get_by_role("region", name="Activity data", exact=True)).to_be_visible()
    page.get_by_role("region", name="Activity data", exact=True).focus()
    expect(page.get_by_role("region", name="Activity data", exact=True)).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_label("Time buckets", exact=True).select_option("week")
    page.get_by_label("Date meaning", exact=True).select_option("first_published")
    page.get_by_role("button", name="Apply filters").click()
    expect(
        page.get_by_role("heading", name="First collected (first publication) over time")
    ).to_be_visible()
    expect(page.get_by_label("Time buckets", exact=True)).to_have_value("week")
    page.get_by_role("link", name="Back to records", exact=True).click()
    expect(page.get_by_label("Date meaning", exact=True)).to_have_value("first_published")
    expect(page.get_by_label("From (inclusive) · UTC", exact=True)).to_have_value("2026-01-09")
    page.goto(f"{server.origin}/analytics?entity=empty")
    expect(page.get_by_text("No eligible posts in this selection.", exact=False)).to_be_visible()
    page.screenshot(path=str(artifacts / "analytics-empty-mobile.png"), full_page=True)
    page.goto(f"{server.origin}/analytics?entity=measurements")
    expect(page.get_by_text("No source analytics provider selected", exact=False)).to_be_visible()
    assert all(urlsplit(url).netloc == urlsplit(server.origin).netloc for url in requests)


def test_readable_fields_and_global_entity_filter(
    showcase: tuple[WebShowcase, ReaderServer], page: Page, tmp_path: Path
) -> None:
    """Content is visible on arrival, structured fields are readable, and global filters use GET."""
    _, server = showcase
    page.goto(f"{server.origin}/entities/discussion?order=asc&page_size=1")
    expect(page.locator(".record-body .text-paragraph")).to_have_count(2)
    expect(page.locator(".collected-fields")).to_have_attribute("open", "")
    raw = (
        page.locator("details")
        .filter(has=page.locator("summary", has_text="Raw data & metadata"))
        .last
    )
    assert raw.get_attribute("open") is None
    page.goto(f"{server.origin}/entities/measurements")
    expect(page.locator(".collected-values .numeric-value").first).to_have_text("0")
    expect(page.locator(".structured-list")).to_be_visible()
    expect(page.locator(".structured-object")).to_be_visible()
    expect(page.get_by_text("Not available (null)", exact=True)).to_be_visible()
    artifacts = Path(os.environ.get("AUDRE_WEB_ARTIFACT_DIR", str(tmp_path / "screenshots")))
    artifacts.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(artifacts / "structured-fields.png"), full_page=True)
    page.get_by_role("navigation", name="Main navigation").get_by_role(
        "link", name="Analytics"
    ).click()
    expect(page.get_by_role("heading", name="All entities", exact=True)).to_be_visible()
    expect(page.get_by_label("Entity", exact=True)).to_have_value("")
    expect(page.get_by_text("78 selected records", exact=False)).to_be_visible()
    page.get_by_label("Entity", exact=True).select_option("reddit_subreddits")
    page.get_by_role("button", name="Apply filters").click()
    expect(page.get_by_text("1 selected records", exact=False)).to_be_visible()
    page.get_by_label("Entity", exact=True).select_option("")
    page.get_by_role("button", name="Apply filters").click()
    expect(page.get_by_text("78 selected records", exact=False)).to_be_visible()
    page.screenshot(path=str(artifacts / "global-analytics.png"), full_page=True)
