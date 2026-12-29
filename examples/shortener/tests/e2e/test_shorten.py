from collections.abc import Iterator

import pytest
from e2e_support.browser import (
    CDN_URL_PATTERN,
    PageProbe,
    applied_count,
    assert_same_document,
    expect_no_partial_request,
    history_entries,
    hold_requests,
    mark_document,
    request_baseline,
    wait_for_apply,
    wait_for_prefetch,
    wait_for_runtime,
)
from e2e_support.settings import CONTEXT_ARGS
from playwright.sync_api import Browser, Page, Request, Route, expect
from shortener.models import Link


pytestmark = pytest.mark.e2e

LATEST_LINKS = "[data-next-zone='latest-links']"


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


def test_creating_a_link_prepends_a_row_without_navigating(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    mark_document(page)

    expect(page.locator(f"{LATEST_LINKS} li")).to_have_count(0)

    seen = applied_count(page)
    page.fill("#id_url", "https://example.com/a/very/long/path")
    page.get_by_role("button", name="Shorten").click()
    wait_for_apply(page, seen)

    expect(page.locator(f"{LATEST_LINKS} li")).to_have_count(1)
    assert_same_document(page)
    assert Link.objects.count() == 1

    posts = [
        response
        for response in next_probe.partial_requests()
        if response.request.method == "POST"
    ]
    assert len(posts) == 1


def test_two_submissions_accumulate_two_rows(page: Page, base_url: str) -> None:
    page.goto(base_url)
    wait_for_runtime(page)

    for _ in range(2):
        seen = applied_count(page)
        page.fill("#id_url", "https://example.com/same")
        page.get_by_role("button", name="Shorten").click()
        wait_for_apply(page, seen)

    expect(page.locator(f"{LATEST_LINKS} li")).to_have_count(2)


@pytest.fixture()
def no_script_page(browser: Browser) -> Iterator[Page]:
    context = browser.new_context(**CONTEXT_ARGS, java_script_enabled=False)

    def blank(route: Route) -> None:
        route.fulfill(status=200, content_type="text/css", body="")

    context.route(CDN_URL_PATTERN, blank)
    yield context.new_page()
    context.close()


def test_a_second_press_over_a_slow_answer_creates_one_link(
    no_script_page: Page, base_url: str
) -> None:
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    no_script_page.route("**/_next/form/**", hold)
    no_script_page.goto(base_url)
    no_script_page.fill("#id_url", "https://example.com/twice")
    button = no_script_page.get_by_role("button", name="Shorten").bounding_box()
    assert button is not None
    answers = []
    for _ in range(2):
        with no_script_page.expect_request("**/_next/form/**"):
            no_script_page.mouse.click(button["x"] + 5, button["y"] + 5)
        no_script_page.context.cookies()
        answers.append(held[-1].fetch(max_redirects=0))

    assert len(held) == 2
    held[-1].fulfill(response=answers[-1])
    expect(no_script_page.locator(f"{LATEST_LINKS} li")).to_have_count(1)
    assert [answer.status for answer in answers] == [302, 302]
    assert Link.objects.count() == 1


def test_a_hover_while_a_link_is_created_keeps_no_list_without_it(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.clock.install()
    page.goto(base_url)
    wait_for_prefetch(page)
    prefetched: list[Request] = []

    def record(request: Request) -> None:
        if "x-next-prefetch" in request.headers:
            prefetched.append(request)

    page.on("request", record)
    created = hold_requests(page, "**/_next/form/**")
    page.fill("#id_url", "https://example.com/while/hovering")
    with page.expect_request("**/_next/form/**"):
        page.get_by_role("button", name="Shorten").click()
    listing = page.get_by_role("navigation", name="Main").get_by_role(
        "link", name="admin"
    )
    listing.hover()
    page.clock.run_for(1_000)
    next_probe.flush()
    assert prefetched == []

    seen = applied_count(page)
    created.release()
    wait_for_apply(page, seen)
    listing.click()

    expect(page).to_have_url(f"{base_url}/admin/")
    link = Link.objects.get()
    expect(page.locator(f"li[data-next-key='{link.slug}']")).to_contain_text(link.url)


def test_a_list_still_loading_when_a_link_is_created_shows_its_row(
    page: Page, base_url: str
) -> None:
    panel = f"{base_url}/admin/"
    page.goto(base_url)
    wait_for_runtime(page)
    mark_document(page)
    created = hold_requests(page, "**/_next/form/**")
    page.fill("#id_url", "https://example.com/while/leaving")
    with page.expect_request("**/_next/form/**"):
        page.get_by_role("button", name="Shorten").click()

    listing = hold_requests(page, panel)
    with page.expect_request(panel) as first:
        page.get_by_role("navigation", name="Main").get_by_role(
            "link", name="admin"
        ).click()
    with page.expect_request(
        lambda request: request.url == panel and request != first.value
    ):
        created.release()
    listing.release()

    rows = page.locator("li[data-next-key]")
    expect(page).to_have_url(panel)
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("https://example.com/while/leaving")
    assert_same_document(page)
    assert history_entries(page) == ["/", "/admin/"]
    assert Link.objects.count() == 1


def test_an_invalid_url_never_reaches_the_server(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)

    field = page.locator("#id_url")
    field.fill("not-a-url")
    seen = request_baseline(page, next_probe)
    page.get_by_role("button", name="Shorten").click()

    assert field.evaluate("element => element.validity.valid") is False
    expect_no_partial_request(page, next_probe, seen)
    expect(page.locator(f"{LATEST_LINKS} li")).to_have_count(0)
    assert Link.objects.count() == 0
