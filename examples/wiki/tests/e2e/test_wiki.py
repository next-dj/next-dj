import re

import pytest
from e2e_support.browser import (
    PageProbe,
    applied_count,
    assert_same_document,
    expect_no_partial_request,
    hold_requests,
    mark_document,
    request_baseline,
    stop_clock,
    type_at_once,
    wait_for_apply,
    wait_for_runtime,
)
from playwright.sync_api import Locator, Page, expect
from wiki.models import Article


pytestmark = pytest.mark.e2e

RESULTS_ZONE = "[data-next-zone='search-results']"
SKELETON = f"{RESULTS_ZONE} [data-search-skeleton]"
QUERY_REQUEST = re.compile(r"/search/\?q=")
QUERY_FIELD = "#id_q"
BODY_FIELD = "#id_body_md"
PREVIEW = "[data-markdown-preview] .markdown-body"
RESERVED_SLUG_ERROR = "This slug collides with a file route."


def seed_articles() -> None:
    Article.objects.create(
        slug="routing-internals",
        title="Routing internals",
        body_md="Deep dive on the URL pipeline.",
    )
    Article.objects.create(
        slug="lifecycle",
        title="Request lifecycle",
        body_md="Every middleware stage in order.",
    )


def results_group(page: Page, title: str) -> Locator:
    return (
        page.locator(RESULTS_ZONE)
        .locator("section")
        .filter(has=page.get_by_role("heading", name=title, exact=True))
    )


def open_create_form(page: Page, base_url: str) -> None:
    page.goto(f"{base_url}/articles/new/")
    wait_for_runtime(page)
    expect(page.locator(PREVIEW)).to_contain_text("Nothing to preview yet.")


def test_runtime_boots_and_serves_its_bundle(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)

    bundle = [
        response
        for response in next_probe.responses
        if response.url.partition("?")[0].endswith("/static/next/next.min.js")
    ]
    assert [response.status for response in bundle] == [200]
    assert page.evaluate("() => typeof window.Next") == "function"
    expect(page.get_by_role("link", name="Routing", exact=True)).to_be_visible()
    expect_no_partial_request(page, next_probe)


def test_typing_narrows_the_search_without_pressing_enter(
    page: Page, base_url: str
) -> None:
    seed_articles()
    page.goto(f"{base_url}/search/")
    wait_for_runtime(page)
    mark_document(page)
    expect(page.locator(RESULTS_ZONE)).to_contain_text(
        "Type a query to search file docs and articles."
    )

    seen = applied_count(page)
    page.locator(QUERY_FIELD).press_sequentially("routing", delay=20)
    wait_for_apply(page, seen)

    file_hits = results_group(page, "File-backed results").locator("li")
    article_hits = results_group(page, "Article results").locator("li")
    expect(file_hits).to_have_count(1)
    expect(file_hits).to_have_text(["Routing"])
    expect(article_hits).to_have_count(1)
    expect(article_hits).to_have_text(["Routing internals"])
    assert_same_document(page)


def test_a_burst_of_keystrokes_collapses_into_one_zone_request(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    seed_articles()
    page.goto(f"{base_url}/search/")
    wait_for_runtime(page)

    seen = applied_count(page)
    type_at_once(page.locator(QUERY_FIELD), "routing")
    wait_for_apply(page, seen)

    expect(page.locator(QUERY_FIELD)).to_have_value("routing")
    requests = next_probe.partial_requests(zone="search-results")
    assert len(requests) == 1
    assert requests[0].request.method == "GET"
    assert "q=routing" in requests[0].url
    assert next_probe.partial_requests() == requests


@pytest.mark.parametrize("by", ["enter", "button"])
def test_submitting_the_search_narrows_it_in_place(
    page: Page, base_url: str, next_probe: PageProbe, by: str
) -> None:
    seed_articles()
    page.clock.install()
    page.goto(f"{base_url}/")
    page.goto(f"{base_url}/search/")
    wait_for_runtime(page)
    mark_document(page)

    stop_clock(page)
    seen = applied_count(page)
    type_at_once(page.locator(QUERY_FIELD), "routing")
    if by == "enter":
        page.locator(QUERY_FIELD).press("Enter")
    else:
        page.get_by_role("button", name="Search").click()
    wait_for_apply(page, seen)

    article_hits = results_group(page, "Article results").locator("li")
    expect(article_hits).to_have_text(["Routing internals"])
    expect(page).to_have_url(f"{base_url}/search/?q=routing")
    assert_same_document(page)
    assert len(next_probe.partial_requests()) == 1

    sent = request_baseline(page, next_probe)
    page.clock.run_for(300)
    expect_no_partial_request(page, next_probe, sent)

    page.clock.resume()
    page.go_back()
    expect(page).to_have_url(f"{base_url}/")


@pytest.mark.parametrize(
    ("action", "address"),
    [("/search/", "/search/?q=routing"), ("/", "/?q=routing")],
    ids=["own-page", "another-page"],
)
def test_a_form_without_a_trigger_submits_without_a_document_load(
    page: Page, base_url: str, action: str, address: str
) -> None:
    seed_articles()
    page.goto(f"{base_url}/search/")
    wait_for_runtime(page)
    mark_document(page)
    field = page.locator(QUERY_FIELD)
    field.evaluate(
        """(field, action) => {
            field.form.removeAttribute("data-next-trigger");
            field.form.setAttribute("target", "_self");
            field.form.setAttribute("action", action);
        }""",
        action,
    )

    field.fill("routing")
    field.press("Enter")

    expect(page).to_have_url(f"{base_url}{address}")
    assert_same_document(page)


def test_a_slow_search_shows_the_skeleton_until_the_results_land(
    page: Page, base_url: str
) -> None:
    seed_articles()
    page.goto(f"{base_url}/search/")
    wait_for_runtime(page)
    results = hold_requests(page, QUERY_REQUEST)
    seen = applied_count(page)
    with page.expect_request(QUERY_REQUEST):
        type_at_once(page.locator(QUERY_FIELD), "routing")

    expect(page.locator(SKELETON)).to_be_visible()

    results.release()
    wait_for_apply(page, seen)

    expect(page.locator(SKELETON)).to_have_count(0)
    article_hits = results_group(page, "Article results").locator("li")
    expect(article_hits).to_have_text(["Routing internals"])


def test_leaving_the_body_field_repaints_the_preview_from_the_server(
    page: Page, base_url: str
) -> None:
    open_create_form(page, base_url)
    mark_document(page)

    seen = applied_count(page)
    page.fill(BODY_FIELD, "# Title\n\nSome **bold** words.")
    page.locator(BODY_FIELD).blur()
    wait_for_apply(page, seen)

    strong = page.locator(f"{PREVIEW} strong")
    expect(page.locator(f"{PREVIEW} h1")).to_have_text("Title")
    expect(strong).to_have_text("bold")
    weight = strong.evaluate("node => window.getComputedStyle(node).fontWeight")
    assert int(weight) > 400
    expect(page.locator(PREVIEW)).not_to_contain_text("**")
    expect(page.locator(BODY_FIELD)).to_have_value("# Title\n\nSome **bold** words.")
    assert_same_document(page)


def test_the_textarea_widget_nests_the_preview_next_to_its_control(
    page: Page, base_url: str
) -> None:
    open_create_form(page, base_url)

    expect(page.locator(f"{BODY_FIELD} + [data-markdown-preview]")).to_have_count(1)

    seen = applied_count(page)
    page.fill(BODY_FIELD, "```\nnested asset\n```")
    page.locator(BODY_FIELD).blur()
    wait_for_apply(page, seen)

    expect(page.locator(f"{PREVIEW} pre")).to_contain_text("nested asset")


def test_the_preview_drops_the_target_of_a_javascript_link(
    page: Page, base_url: str
) -> None:
    open_create_form(page, base_url)

    seen = applied_count(page)
    page.fill(BODY_FIELD, "[x](java\nscript:alert(1))")
    page.locator(BODY_FIELD).blur()
    wait_for_apply(page, seen)

    link = page.locator(f"{PREVIEW} a")
    expect(link).to_have_text("x")
    expect(link).not_to_have_attribute("href", re.compile(".*"))


def test_publishing_an_article_opens_its_url(page: Page, base_url: str) -> None:
    open_create_form(page, base_url)

    page.fill("#id_slug", "hybrid-routing")
    page.fill("#id_title", "Hybrid routing")
    page.fill(BODY_FIELD, "Served by **two** stores.")
    page.get_by_role("button", name="Publish").click()

    expect(page).to_have_url(f"{base_url}/wiki/hybrid-routing/")
    expect(page.locator("article strong")).to_have_text("two")
    assert Article.objects.count() == 1

    page.goto(f"{base_url}/wiki/hybrid-routing/")

    expect(page.get_by_role("heading", name="Hybrid routing")).to_be_visible()
    expect(page.get_by_role("link", name="Edit this article")).to_have_attribute(
        "href", "/articles/edit/hybrid-routing/"
    )


def test_a_reserved_slug_reports_the_error_and_keeps_the_preview(
    page: Page, base_url: str
) -> None:
    open_create_form(page, base_url)
    page.fill("#id_slug", "docs")
    page.fill("#id_title", "Docs")
    page.fill(BODY_FIELD, "Some **bold** words.")

    seen = applied_count(page)
    page.get_by_role("button", name="Publish").click()
    wait_for_apply(page, seen)

    expect(page.get_by_text(RESERVED_SLUG_ERROR)).to_be_visible()
    expect(page).to_have_url(f"{base_url}/articles/new/")
    expect(page.locator(f"{PREVIEW} strong")).to_have_text("bold")
    expect(page.locator(BODY_FIELD)).to_have_value("Some **bold** words.")
    assert Article.objects.count() == 0

    seen = applied_count(page)
    page.fill(BODY_FIELD, "Now _italic_ instead.")
    page.locator(BODY_FIELD).blur()
    wait_for_apply(page, seen)

    expect(page.locator(f"{PREVIEW} em")).to_have_text("italic")
    expect(page.locator(f"{PREVIEW} strong")).to_have_count(0)
