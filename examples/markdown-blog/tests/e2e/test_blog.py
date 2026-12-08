import pytest
from blog.posts import load_post
from e2e_support.browser import (
    PageProbe,
    assert_same_document,
    mark_document,
    wait_for_runtime,
)
from playwright.sync_api import Page, Route, expect


pytestmark = pytest.mark.e2e

SHARE = "[data-share]"
META_BAR = "article header div"
BODY = "article > div.prose"
TRAIL = "nav[aria-label='Breadcrumb']"
LANDING = "[data-landing]"
TALL = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="4000"></svg>'
FULL_HEIGHT = "<style>html, body { height: 100%; }</style>"
TALL_IMAGE = '<img src="/tall.svg" alt="">'


def open_post(page: Page, base_url: str, slug: str) -> None:
    page.context.grant_permissions(
        ["clipboard-read", "clipboard-write"], origin=base_url
    )
    page.goto(f"{base_url}/posts/{slug}/")
    wait_for_runtime(page)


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
    expect(page.get_by_role("link", name="Welcome to the blog")).to_be_visible()


def test_a_post_renders_its_markdown_body_and_reading_time(
    page: Page, base_url: str
) -> None:
    open_post(page, base_url, "hello-world")

    expect(page.locator("article header h1")).to_have_text("Hello, world")
    expect(page.locator(f"{BODY} h1")).to_have_count(0)
    code = page.locator(f"{BODY} pre code")
    expect(code).to_have_count(1)
    expect(code).to_contain_text('print("hello, world")')
    expect(page.locator(META_BAR)).to_contain_text(
        f"~ {load_post('hello-world').reading_minutes} min read"
    )
    expect(page.locator(META_BAR)).to_contain_text("/posts/hello-world/")


def test_the_share_button_copies_the_title_and_the_current_url(
    page: Page, base_url: str
) -> None:
    open_post(page, base_url, "welcome")
    button = page.locator(SHARE)
    expect(button).to_have_text("📎 Share")

    button.click()

    expect(button).to_have_text("✓ Copied")
    assert page.evaluate("() => navigator.clipboard.readText()") == (
        f"Welcome to the blog - {base_url}/posts/welcome/"
    )
    assert page.evaluate("() => window.Next.context.post.title") == (
        "Welcome to the blog"
    )


def test_the_index_lists_the_posts_without_a_share_button(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)

    expect(page.locator(SHARE)).to_have_count(0)
    expect(page.locator("main li")).to_have_count(2)
    assert page.evaluate("() => window.Next.context.post") is None

    page.get_by_role("link", name="Welcome to the blog").click()

    expect(page).to_have_url(f"{base_url}/posts/welcome/")
    expect(page.locator(SHARE)).to_have_count(1)


def test_the_breadcrumb_trail_leads_back_to_the_index(
    page: Page, base_url: str
) -> None:
    open_post(page, base_url, "welcome")
    trail = page.locator(TRAIL)
    expect(trail.locator("[aria-current='page']")).to_have_text("Welcome to the blog")

    trail.get_by_role("link", name="Home").click()

    expect(page).to_have_url(f"{base_url}/")
    expect(page.get_by_role("link", name="Hello, world")).to_be_visible()


def test_the_print_view_drops_the_site_chrome_and_keeps_the_post(
    page: Page, base_url: str
) -> None:
    page.goto(f"{base_url}/posts/welcome/print/")
    wait_for_runtime(page)

    expect(page).to_have_title("Welcome to the blog · next.dj blog")
    expect(page.get_by_role("heading", level=1)).to_have_text("Welcome to the blog")
    expect(page.get_by_role("heading", name="Why Markdown?")).to_be_visible()
    expect(page.locator(SHARE)).to_have_count(0)
    expect(page.locator(TRAIL)).to_have_count(0)
    expect(page.get_by_text("next.dj blog", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="About")).to_have_count(0)


def test_the_print_stylesheet_hides_the_footer_only_when_printing(
    page: Page, base_url: str
) -> None:
    page.goto(f"{base_url}/posts/welcome/print/")
    footer = page.locator(".print-footer")

    expect(footer).to_be_visible()
    page.emulate_media(media="print")
    expect(footer).to_be_hidden()
    page.emulate_media(media="screen")
    expect(footer).to_be_visible()


def test_the_post_page_opens_its_print_view_and_the_view_links_back(
    page: Page, base_url: str
) -> None:
    open_post(page, base_url, "welcome")

    page.get_by_role("link", name="Print view").click()

    expect(page).to_have_url(f"{base_url}/posts/welcome/print/")
    page.get_by_role("link", name="Back to the post").click()
    expect(page).to_have_url(f"{base_url}/posts/welcome/")
    expect(page.locator(SHARE)).to_have_count(1)


def test_a_post_embedding_a_script_loads_whole_and_runs_it(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    mark_document(page)

    page.get_by_role("link", name="Welcome to the blog").click()

    expect(page).to_have_url(f"{base_url}/posts/welcome/")
    expect(page.locator("[data-embed]")).to_have_text("Embedded widget")
    assert page.evaluate("() => window.__stillHere") is None


def test_only_a_post_opened_as_a_document_greets_the_reader(
    page: Page, base_url: str
) -> None:
    open_post(page, base_url, "hello-world")
    expect(page.locator(LANDING)).to_contain_text("New here?")

    page.goto(base_url)
    wait_for_runtime(page)
    mark_document(page)
    page.get_by_role("link", name="Hello, world").click()

    expect(page).to_have_url(f"{base_url}/posts/hello-world/")
    expect(page.locator("article header h1")).to_have_text("Hello, world")
    expect(page.locator(f"{BODY} pre code")).to_have_count(1)
    expect(page.locator(LANDING)).to_have_count(0)
    assert_same_document(page)


def serve_tall(route: Route) -> None:
    route.fulfill(
        content_type="image/svg+xml", headers={"cache-control": "no-store"}, body=TALL
    )


def test_a_return_to_a_full_height_page_restores_its_scroll_as_the_page_grows(
    page: Page, base_url: str
) -> None:
    held: list[Route] = []

    def hold(route: Route) -> None:
        held.append(route)

    def inject(route: Route) -> None:
        body = route.fetch().text()
        body = body.replace("</head>", f"{FULL_HEIGHT}</head>")
        body = body.replace("</body>", f"{TALL_IMAGE}</body>")
        route.fulfill(content_type="text/html", body=body)

    page.route(f"{base_url}/", inject)
    page.route(f"{base_url}/tall.svg", serve_tall)
    page.goto(base_url)
    wait_for_runtime(page)
    page.wait_for_function("() => document.documentElement.scrollHeight > 3000")
    page.evaluate("() => scrollTo(0, 2000)")
    page.wait_for_function("() => scrollY === 2000")

    page.unroute(f"{base_url}/tall.svg", serve_tall)
    page.route(f"{base_url}/tall.svg", hold)
    page.goto(f"{base_url}/posts/welcome/")
    wait_for_runtime(page)
    page.go_back(wait_until="commit")
    page.wait_for_function("() => window.Next?.router !== undefined")
    expect(page.locator("img[src='/tall.svg']")).to_have_count(1)
    assert page.evaluate("() => document.documentElement.scrollHeight") < 2000

    for route in held:
        serve_tall(route)
    page.wait_for_function("() => scrollY === 2000")
