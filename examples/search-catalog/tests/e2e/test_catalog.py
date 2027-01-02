import re
from collections.abc import Callable

import pytest
from e2e_support.browser import (
    PageProbe,
    applied_count,
    assert_same_document,
    hold_requests,
    mark_document,
    type_at_once,
    wait_for_apply,
    wait_for_runtime,
)
from playwright.sync_api import Locator, Page, Request, expect


pytestmark = pytest.mark.e2e

RESULTS = "[data-next-zone='catalog-results'] li"
COUNT = "[data-next-zone='catalog-count']"
SENTINEL = "[data-next-key='catalog-results-more']"
SHOW_MORE = "a[data-next-key='catalog-results-more']"
END_MARKER = "[data-next-key='catalog-results-more'] [data-catalog-end]"
SHOW_EARLIER = "a[data-next-key='catalog-results-less']:not([hidden])"
SEARCH = "#filter-q"
HELP = "[data-filter-help]"
SEARCH_CHIP = "[data-active-filter='q']"
FIRST_CARD = "[data-next-zone='catalog-results'] li:first-child [data-product-card]"

TAG_FIRST_ROW = (
    "() => { document.querySelector"
    "(\"[data-next-zone='catalog-results'] li\").keptAcrossAppends = true; }"
)
READ_FIRST_ROW_TAG = (
    "() => document.querySelector"
    "(\"[data-next-zone='catalog-results'] li\").keptAcrossAppends"
)
ROWS_AT_LOAD = 18
DIALOG = "dialog[data-next-dialog]"
MODAL = "dialog[data-next-dialog]:modal"
LISTING_URL = re.compile(r"/catalog/\?")
COUNT_SETTLED = """() => {
    window.settled = 0;
    window.Next.on("partial:settled", () => { window.settled += 1; });
}"""
ANY_SETTLED = "() => window.settled > 0"


@pytest.fixture()
def decided_visitor(page: Page, base_url: str) -> None:
    page.context.add_cookies(
        [{"name": "next_consent", "value": "2::1700000000", "url": base_url}]
    )


def window_url(base_url: str, page_number: int) -> str:
    return f"{base_url}/catalog/?page={page_number}&_restore=page"


def open_listing(page: Page, base_url: str) -> None:
    page.goto(f"{base_url}/catalog/")
    wait_for_runtime(page)
    expect(page.locator(RESULTS)).to_have_count(ROWS_AT_LOAD)
    expect(page).to_have_url(window_url(base_url, 3))


def sent_since(probe: PageProbe, mark: int) -> list[str]:
    return [
        response.url.split("/catalog/")[1]
        for response in probe.partial_requests(since=mark)
    ]


def scroll_of(page: Page) -> int:
    return page.evaluate("() => Math.round(window.scrollY)")


def load_next_batch(page: Page, base_url: str) -> None:
    meet_sentinel(page)
    expect(page.locator(RESULTS)).to_have_count(24)
    expect(page).to_have_url(window_url(base_url, 4))


def is_filter(request: Request) -> bool:
    return "q=Item+1" in request.url and "page=" not in request.url


def is_next_batch(request: Request) -> bool:
    return "page=4" in request.url and "q=" not in request.url


def press_show_more(page: Page) -> None:
    page.locator(SHOW_MORE).dispatch_event("click")


def meet_sentinel(page: Page) -> None:
    page.locator(SENTINEL).evaluate("element => element.scrollIntoView()")


def filtered_rows(page: Page) -> Locator:
    return page.locator(RESULTS).filter(has_text="Item 1")


def expect_filtered_rows(page: Page, count: int) -> None:
    expect(page.locator(RESULTS)).to_have_count(count)
    expect(filtered_rows(page)).to_have_count(count)


def test_runtime_boots_and_serves_its_bundle(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    open_listing(page, base_url)

    bundle = [
        response
        for response in next_probe.responses
        if response.url.partition("?")[0].endswith("/static/next/next.min.js")
    ]
    assert [response.status for response in bundle] == [200]
    assert page.evaluate("() => typeof window.Next") == "function"


def test_a_sentinel_in_view_at_load_brings_its_batch_and_records_it(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    open_listing(page, base_url)

    expect(page.locator(SHOW_MORE)).to_have_attribute("href", re.compile(r"page=4"))
    assert sent_since(next_probe, 0) == ["?page=2", "?page=3"]


def test_typing_narrows_the_listing_without_pressing_enter(
    page: Page, base_url: str, demo_data: None
) -> None:
    open_listing(page, base_url)
    expect(page.locator(COUNT)).to_have_text("25 products")
    expect(page.locator(SEARCH_CHIP)).to_have_count(0)

    seen = applied_count(page)
    page.locator(SEARCH).press_sequentially("iph", delay=30)
    wait_for_apply(page, seen)

    expect(page.locator(RESULTS)).to_have_count(1)
    expect(page.locator(FIRST_CARD)).to_contain_text("iPhone 15")
    expect(page.locator(COUNT)).to_have_text("1 products")
    expect(page.locator(SEARCH_CHIP)).to_contain_text("Search iph")


def test_a_burst_of_keystrokes_collapses_into_one_request(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    open_listing(page, base_url)
    mark = len(next_probe.responses)
    held = hold_requests(page, LISTING_URL, lambda request: "page=" in request.url)

    seen = applied_count(page)
    type_at_once(page.locator(SEARCH), "Item 1")
    wait_for_apply(page, seen)

    expect(page.locator(SEARCH)).to_have_value("Item 1")
    expect(page.locator(COUNT)).to_have_text("10 products")
    requests = next_probe.partial_requests(since=mark)
    assert len(requests) == 1
    assert requests[0].request.method == "GET"
    assert "q=Item+1" in requests[0].url
    held.release()
    meet_sentinel(page)
    expect(page.locator(RESULTS)).to_have_count(10)


def test_the_apply_button_filters_without_loading_the_page(
    page: Page, base_url: str, demo_data: None, decided_visitor: None
) -> None:
    open_listing(page, base_url)
    mark_document(page)

    seen = applied_count(page)
    page.locator("input[name='price_max']").fill("50")
    page.get_by_role("button", name="Apply filters").click()
    wait_for_apply(page, seen)

    expect(page).to_have_url(re.compile(r"price_max=50"))
    expect(page.locator("[data-active-filter='price_max']")).to_have_count(1)
    expect(page.locator("input[name='price_max']")).to_have_value("50")
    assert_same_document(page)


def test_the_live_filter_syncs_the_address_without_a_history_entry(
    page: Page, base_url: str, demo_data: None
) -> None:
    page.goto(f"{base_url}/")
    open_listing(page, base_url)

    seen = applied_count(page)
    page.locator(SEARCH).press_sequentially("iph", delay=30)
    wait_for_apply(page, seen)
    expect(page).to_have_url(re.compile(r"\?q=iph&"))

    page.go_back()
    expect(page).to_have_url(f"{base_url}/")


def test_changing_the_sort_select_refetches_the_listing(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    open_listing(page, base_url)
    expect(page.locator(FIRST_CARD)).to_contain_text("iPhone 15")
    mark = len(next_probe.responses)
    held = hold_requests(page, LISTING_URL, lambda request: "page=" in request.url)

    seen = applied_count(page)
    page.select_option("select[name='sort']", "price_asc")
    wait_for_apply(page, seen)

    expect(page.locator(FIRST_CARD)).to_contain_text("Item 00")
    expect(page).to_have_url(re.compile(r"sort=price_asc"))
    assert len(next_probe.partial_requests(since=mark)) == 1
    held.release()


def test_a_preset_pushes_the_url_and_back_restores_the_rows_of_the_batches(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    open_listing(page, base_url)
    load_next_batch(page, base_url)

    seen = applied_count(page)
    page.get_by_role("button", name="Cheapest first").dispatch_event("click")
    wait_for_apply(page, seen)

    expect(page.locator(FIRST_CARD)).to_contain_text("Item 00")
    expect(page).to_have_url(re.compile(r"/catalog/\?.*sort=price_asc"))
    expect(page.locator(RESULTS)).to_have_count(ROWS_AT_LOAD)
    mark = len(next_probe.responses)

    page.go_back()

    expect(page).to_have_url(window_url(base_url, 4))
    expect(page.locator(RESULTS)).to_have_count(24)
    expect(page.locator(FIRST_CARD)).to_contain_text("iPhone 15")
    assert sent_since(next_probe, mark) == ["?page=4&_restore=page"]


def test_a_quick_view_and_back_keeps_the_rows_and_the_scroll(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    open_listing(page, base_url)
    load_next_batch(page, base_url)
    card = page.locator(RESULTS).nth(9).locator("a")
    card.scroll_into_view_if_needed()
    scroll = scroll_of(page)
    seen = applied_count(page)
    card.click()
    wait_for_apply(page, seen)
    expect(page.locator(MODAL)).to_have_count(1)
    mark = len(next_probe.responses)

    page.go_back()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_url(window_url(base_url, 4))
    expect(page.locator(RESULTS)).to_have_count(24)
    assert scroll_of(page) == scroll
    assert sent_since(next_probe, mark) == []


def filter_the_listing(page: Page, base_url: str) -> None:
    type_at_once(page.locator(SEARCH), "Item 1")
    expect_filtered_rows(page, 10)
    expect(page).to_have_url(re.compile(r"/catalog/\?.*q=Item\+1.*&page=2"))


@pytest.mark.parametrize(
    ("change_the_listing", "rows"),
    [
        pytest.param(load_next_batch, 24, id="batch"),
        pytest.param(filter_the_listing, 10, id="filter"),
    ],
)
def test_back_from_another_page_restores_the_rows_and_the_scroll_without_a_request(
    page: Page,
    base_url: str,
    demo_data: None,
    next_probe: PageProbe,
    change_the_listing: Callable[[Page, str], None],
    rows: int,
) -> None:
    open_listing(page, base_url)
    change_the_listing(page, base_url)
    listing = page.url
    page.locator(RESULTS).nth(9).scroll_into_view_if_needed()
    scroll = scroll_of(page)
    mark_document(page)
    page.locator("a[href='/']").first.dispatch_event("click")
    expect(page).to_have_url(f"{base_url}/")
    expect(page.locator(RESULTS)).to_have_count(0)
    mark = len(next_probe.responses)

    page.go_back()

    expect(page).to_have_url(listing)
    expect(page.locator(RESULTS)).to_have_count(rows)
    page.wait_for_function("(at) => Math.round(window.scrollY) === at", arg=scroll)
    assert sent_since(next_probe, mark) == []
    assert_same_document(page)


def press_escape(page: Page) -> None:
    page.keyboard.press("Escape")


def press_back(page: Page) -> None:
    page.go_back()


@pytest.mark.parametrize(
    "leave",
    [pytest.param(press_escape, id="escape"), pytest.param(press_back, id="back")],
)
def test_a_filter_fired_under_the_quick_view_survives_its_close_and_a_reload(
    page: Page, base_url: str, demo_data: None, leave: Callable[[Page], None]
) -> None:
    open_listing(page, base_url)
    held = hold_requests(page, LISTING_URL, is_filter)
    with page.expect_request(is_filter):
        type_at_once(page.locator(SEARCH), "Item 1")

    page.locator(FIRST_CARD).locator("a").click()
    expect(page.locator(MODAL)).to_have_count(1)
    held.release()
    expect(page.locator(COUNT)).to_have_text("10 products")
    assert page.url == f"{base_url}/catalog/electronics/iphone-15/"

    leave(page)

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_url(re.compile(r"/catalog/\?.*q=Item\+1"))
    expect(filtered_rows(page).first).to_be_visible()
    meet_sentinel(page)
    expect_filtered_rows(page, 10)

    page.reload()
    wait_for_runtime(page)
    expect(page.locator(SEARCH)).to_have_value("Item 1")
    expect_filtered_rows(page, 10)
    assert "q=Item+1" in page.url


def test_a_slow_back_lands_under_a_quick_view_opened_while_it_was_on_its_way(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    category = f"{base_url}/catalog/electronics/"
    page.goto(category)
    wait_for_runtime(page)
    page.get_by_role("main").get_by_role("link", name="All products").click()
    expect(page.locator(RESULTS)).to_have_count(ROWS_AT_LOAD)
    expect(page).to_have_url(window_url(base_url, 3))
    page.reload()
    wait_for_runtime(page)
    expect(page.locator(RESULTS)).to_have_count(ROWS_AT_LOAD)
    mark = len(next_probe.responses)
    held = hold_requests(
        page, category, lambda request: "x-next-zone" not in request.headers
    )

    with page.expect_request(category):
        page.go_back()
    type_at_once(page.locator(SEARCH), "Item 1")
    expect(page.locator(COUNT)).to_have_text("10 products")
    seen = applied_count(page)
    page.locator(FIRST_CARD).locator("a").click()
    wait_for_apply(page, seen)
    expect(page.locator(MODAL)).to_have_count(1)
    peek = page.url
    held.release()

    heading = page.locator("h2", has_text="Electronics products")
    expect(heading).to_have_count(1)
    expect(page.locator(MODAL)).to_have_count(1)
    assert page.url == peek

    page.keyboard.press("Escape")

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_url(category)
    expect(page).to_have_title("Electronics · next.dj catalog")
    expect(heading).to_be_visible()
    old_listing = [
        response.url
        for response in next_probe.partial_requests("catalog-results-more", since=mark)
    ]
    assert old_listing
    assert all(url.startswith(f"{base_url}/catalog/?") for url in old_listing)


def test_revealing_the_sentinel_appends_the_next_page(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    open_listing(page, base_url)
    page.evaluate(TAG_FIRST_ROW)

    load_next_batch(page, base_url)

    assert page.evaluate(READ_FIRST_ROW_TAG) is True
    assert sent_since(next_probe, 0) == ["?page=2", "?page=3", "?page=4"]
    expect(page.locator(FIRST_CARD)).to_contain_text("iPhone 15")
    expect(page.locator(SENTINEL)).to_have_count(1)
    assert page.locator(SENTINEL).get_attribute("data-next-merge") == "append"
    assert "page=5" in page.locator(SENTINEL).get_attribute("href")


def test_the_sentinel_walks_the_pages_once_and_then_retires(
    page: Page,
    base_url: str,
    demo_data: None,
    next_probe: PageProbe,
    decided_visitor: None,
) -> None:
    open_listing(page, base_url)

    for total in (24, 25):
        page.locator(SENTINEL).scroll_into_view_if_needed()
        expect(page.locator(RESULTS)).to_have_count(total)

    fetched = [
        response.url.split("/catalog/")[1] for response in next_probe.partial_requests()
    ]
    assert fetched == ["?page=2", "?page=3", "?page=4", "?page=5"]

    expect(page.locator(SHOW_MORE)).to_have_count(0)
    expect(page.locator(END_MARKER)).to_have_count(1)
    expect(page.locator(END_MARKER)).to_have_text("End of results.")

    page.locator(SENTINEL).scroll_into_view_if_needed()
    page.locator(SENTINEL).click()

    seen = applied_count(page)
    type_at_once(page.locator(SEARCH), "iph")
    wait_for_apply(page, seen)

    settled = [
        response.url.split("/catalog/")[1] for response in next_probe.partial_requests()
    ]
    assert settled[:4] == fetched
    assert len(settled) == 5
    assert "q=iph" in settled[4]
    expect(page.locator(RESULTS)).to_have_count(1)
    expect(page.locator(END_MARKER)).to_have_count(1)


@pytest.mark.parametrize(
    "ask_for_more",
    [
        pytest.param(press_show_more, id="pressed"),
        pytest.param(meet_sentinel, id="sentinel-met"),
    ],
)
def test_more_rows_asked_for_under_a_filter_on_its_way_never_reach_the_list(
    page: Page,
    base_url: str,
    demo_data: None,
    next_probe: PageProbe,
    ask_for_more: Callable[[Page], None],
) -> None:
    open_listing(page, base_url)
    mark = len(next_probe.responses)
    held = hold_requests(page, LISTING_URL, is_filter)
    with page.expect_request(is_filter):
        type_at_once(page.locator(SEARCH), "Item 1")
    page.evaluate(COUNT_SETTLED)

    ask_for_more(page)
    page.wait_for_function(ANY_SETTLED)
    held.release()

    expect(page.locator(COUNT)).to_have_text("10 products")
    expect(filtered_rows(page).first).to_be_visible()
    meet_sentinel(page)
    expect_filtered_rows(page, 10)
    expect(page.locator(END_MARKER)).to_have_count(1)
    filtered, batch = next_probe.partial_requests(since=mark)
    assert is_filter(filtered.request)
    assert "q=Item+1" in batch.url
    assert "page=2" in batch.url


def test_a_filter_sent_over_a_batch_on_its_way_wins_and_the_sentinel_goes_on(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    open_listing(page, base_url)
    mark = len(next_probe.responses)
    held = hold_requests(page, LISTING_URL, is_next_batch)
    with page.expect_request(is_next_batch):
        meet_sentinel(page)

    type_at_once(page.locator(SEARCH), "Item 1")
    expect(page.locator(COUNT)).to_have_text("10 products")
    expect_filtered_rows(page, 10)
    held.release()

    meet_sentinel(page)
    expect_filtered_rows(page, 10)
    expect(page.locator(END_MARKER)).to_have_count(1)
    filtered, batch = next_probe.partial_requests(since=mark)
    assert is_filter(filtered.request)
    assert "q=Item+1" in batch.url
    assert "page=2" in batch.url


def test_scrolling_records_the_window_and_a_reload_restores_it(
    page: Page, base_url: str, demo_data: None
) -> None:
    open_listing(page, base_url)
    load_next_batch(page, base_url)
    page.evaluate("() => window.scrollTo(0, 0)")

    page.reload()
    wait_for_runtime(page)
    expect(page.locator(RESULTS)).to_have_count(24)
    expect(page.locator(FIRST_CARD)).to_contain_text("iPhone 15")
    expect(page.locator(SHOW_EARLIER)).to_have_count(0)


def test_a_deep_link_grows_upward_on_demand(
    page: Page, base_url: str, demo_data: None, next_probe: PageProbe
) -> None:
    page.goto(f"{base_url}/catalog/?page=3")
    wait_for_runtime(page)
    expect(page.locator(RESULTS)).to_have_count(13)
    expect(page).to_have_url(window_url(base_url, 5))

    page.locator(SHOW_EARLIER).click()
    expect(page.locator(RESULTS)).to_have_count(19)
    expect(page.locator(SHOW_EARLIER)).to_have_attribute("href", "?page=1")

    page.locator(SHOW_EARLIER).click()
    expect(page.locator(RESULTS)).to_have_count(25)
    expect(page.locator(FIRST_CARD)).to_contain_text("iPhone 15")
    expect(page.locator(SHOW_EARLIER)).to_have_count(0)
    assert sent_since(next_probe, 0) == ["?page=4", "?page=5", "?page=2", "?page=1"]


def test_the_slash_hotkey_focuses_the_search_field(
    page: Page, base_url: str, demo_data: None
) -> None:
    open_listing(page, base_url)
    page.locator("h1").click()
    expect(page.locator(SEARCH)).not_to_be_focused()

    page.keyboard.press("/")

    expect(page.locator(SEARCH)).to_be_focused()
    expect(page.locator(SEARCH)).to_have_value("")

    page.keyboard.press("/")

    expect(page.locator(SEARCH)).to_have_value("/")


def test_the_minlength_hint_follows_the_field_state(
    page: Page, base_url: str, demo_data: None
) -> None:
    open_listing(page, base_url)
    expect(page.locator(HELP)).to_have_text("Type at least 3 characters.")

    page.locator(SEARCH).fill("ip")

    expect(page.locator(HELP)).to_have_text(
        "Need 1 more, at least 3 characters in total."
    )
    assert page.locator(SEARCH).evaluate("field => field.validity.valid") is False

    seen = applied_count(page)
    page.locator(SEARCH).fill("iph")
    wait_for_apply(page, seen)

    expect(page.locator(HELP)).to_have_text(
        "Looks good — typing filters the catalog live."
    )
    assert page.locator(SEARCH).evaluate("field => field.validity.valid") is True


def test_a_preset_renames_the_tab_without_a_reload(
    page: Page, base_url: str, demo_data: None
) -> None:
    open_listing(page, base_url)
    expect(page).to_have_title("All products · next.dj catalog")
    mark_document(page)

    seen = applied_count(page)
    page.get_by_role("button", name="Cheapest first").click()
    wait_for_apply(page, seen)

    expect(page).to_have_title("Cheapest first · next.dj catalog")
    assert_same_document(page)
