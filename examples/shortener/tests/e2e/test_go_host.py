from urllib.parse import urlsplit

import pytest
from config.hosts import APP_HOST, GO_HOST
from e2e_support.browser import (
    applied_count,
    assert_same_document,
    mark_document,
    wait_for_apply,
    wait_for_runtime,
)
from playwright.sync_api import Page, expect
from shortener.cache import pending_clicks
from shortener.models import Link


pytestmark = pytest.mark.e2e

SLUG = "scoped"


def origin_of(base_url: str, host: str) -> str:
    return f"http://{host}:{urlsplit(base_url).port}"


def test_the_short_address_opens_the_destination_from_its_own_host(
    page: Page, base_url: str
) -> None:
    Link.objects.create(slug=SLUG, url=f"{base_url}/admin/")
    page.goto(f"{base_url}/admin/links/{SLUG}/")
    wait_for_runtime(page)

    address = f"{origin_of(base_url, GO_HOST)}/{SLUG}/"
    with page.expect_request(address):
        page.get_by_role("link", name=address).click()

    expect(page).to_have_url(f"{base_url}/admin/")
    assert pending_clicks()[SLUG] == 1


def test_the_lookup_shows_the_destination_and_counts_no_click(
    page: Page, base_url: str
) -> None:
    Link.objects.create(slug=SLUG, url="https://example.com/target")
    go = origin_of(base_url, GO_HOST)
    page.goto(go)
    wait_for_runtime(page)

    page.get_by_role("textbox").fill(SLUG)
    page.get_by_role("button", name="Preview").click()

    expect(page).to_have_url(f"{go}/preview/{SLUG}/")
    expect(page.get_by_text("https://example.com/target")).to_be_visible()

    wait_for_runtime(page)
    mark_document(page)
    page.get_by_role("navigation", name="Main").get_by_role(
        "link", name="Look up a link"
    ).click()

    expect(page).to_have_url(f"{go}/")
    assert_same_document(page)
    assert pending_clicks() == {}


def test_an_unknown_slug_is_named_in_place(page: Page, base_url: str) -> None:
    go = origin_of(base_url, GO_HOST)
    page.goto(go)
    wait_for_runtime(page)
    mark_document(page)

    seen = applied_count(page)
    page.get_by_role("textbox").fill("ghost")
    page.get_by_role("button", name="Preview").click()
    wait_for_apply(page, seen)

    expect(page.get_by_text("No short link has this slug.")).to_be_visible()
    expect(page).to_have_url(f"{go}/")
    assert_same_document(page)


def test_the_lookup_links_to_the_shortener_on_its_host(
    page: Page, base_url: str
) -> None:
    page.goto(origin_of(base_url, GO_HOST))
    wait_for_runtime(page)

    page.get_by_role("link", name="Shorten a URL").click()

    expect(page.get_by_role("button", name="Shorten")).to_be_visible()
    assert page.url == f"{origin_of(base_url, APP_HOST)}/"
