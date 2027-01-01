import re
from collections.abc import Callable

import pytest
from admin_audit.models import AdminActivityLog
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from e2e_support.browser import (
    HeldRequests,
    PageProbe,
    applied_count,
    expect_no_partial_request,
    history_entries,
    hold_requests,
    request_baseline,
    wait_for_apply,
    wait_for_runtime,
)
from library.models import Book, Chapter
from playwright.sync_api import Locator, Page, Request, expect


pytestmark = pytest.mark.e2e

DASHBOARD_PANELS = "dashboard-panels"
DEFERRED_BLOCK = "[data-next-defer='load']"
DIALOG = "dialog[data-next-dialog]"
BULK_TOGGLE = "thead input[data-bulk-toggle]"
ROW_BOXES = "tbody input[name='_selected_action']"
CHECKED_BOXES = "tbody input[name='_selected_action']:checked"
STATUS_CELLS = "tbody tr td:nth-child(5)"
COUNT_BADGE = "[data-inline-count='chapter']"
REQUIRED_ERROR = "This field is required."
DUPLICATE_ERROR = "Chapter with this Book and Number already exists."
LOGIN_URL = re.compile(r"/admin/login/")
COUNT_IDS = (
    "() => { const ids = [...document.querySelectorAll('[id]')].map(n => n.id);"
    " return ids.length - new Set(ids).size; }"
)

SKIP_NATIVE_CHECKS = (
    "title => { title.form.noValidate = true; return title.form.action; }"
)
TAG_ROW = (
    "(pk) => { document.querySelector"
    "(`form[data-next-key='${pk}']`).survivedTheSave = true; }"
)
READ_ROW_TAG = (
    "(pk) => document.querySelector(`form[data-next-key='${pk}']`).survivedTheSave"
)
ROW_WAS_REPLACED = f"{READ_ROW_TAG} === undefined"


def inline_row(page: Page, pk: int) -> Locator:
    return page.locator(f"form[data-next-key='{pk}']")


def add_row_form(page: Page) -> Locator:
    return page.locator("form[data-next-key='chapter']")


def open_change_page(page: Page, base_url: str, book: Book) -> None:
    page.goto(f"{base_url}/admin/library/book/{book.pk}/change/")
    wait_for_runtime(page)


def is_save(request: Request) -> bool:
    return request.method == "POST" and "x-next-validate" not in request.headers


def hold_save_without_title(
    page: Page, title: Locator, editor: Page | Locator
) -> HeldRequests:
    held = hold_requests(page, title.evaluate(SKIP_NATIVE_CHECKS), is_save)
    title.fill("")
    with page.expect_request(is_save):
        editor.get_by_role("button", name="Save", exact=True).first.click()
    return held


def submit_new_chapter(page: Page) -> Locator:
    add_form = add_row_form(page)
    add_form.locator("#id_chapter_add_number").fill("3")
    add_form.locator("#id_chapter_add_title").fill("Climax")
    add_form.locator("#id_chapter_add_word_count").fill("300")
    add_form.get_by_role("button", name="Add chapter").click()
    dialog = page.locator(DIALOG)
    expect(dialog).to_have_count(1)
    expect(dialog.locator("#id_chapter_title")).to_have_value("Climax")
    return dialog


def test_runtime_boots_and_serves_its_bundle(
    page: Page, base_url: str, signed_in: None, next_probe: PageProbe
) -> None:
    page.goto(f"{base_url}/admin/")
    wait_for_runtime(page)

    bundle = [
        response
        for response in next_probe.responses
        if response.url.partition("?")[0].endswith("/static/next/next.min.js")
    ]
    assert [response.status for response in bundle] == [200]
    assert page.evaluate("() => typeof window.Next") == "function"
    expect(page.get_by_role("heading", name="Library")).to_be_visible()
    expect_no_partial_request(page, next_probe)


def test_an_anonymous_visit_lands_on_the_login_form_and_signing_in_returns(
    page: Page, base_url: str, admin_user: User
) -> None:
    page.goto(f"{base_url}/admin/")

    expect(page).to_have_url(f"{base_url}/admin/login/?next=/admin/")
    wait_for_runtime(page)
    expect(page.locator("#id_username")).to_be_focused()

    page.fill("#id_username", "admin")
    page.fill("#id_password", "admin-pass")
    page.get_by_role("button", name="Sign in").click()

    expect(page).to_have_url(f"{base_url}/admin/")
    expect(page.get_by_text("Welcome, admin.")).to_be_visible()
    expect(page.get_by_role("button", name="Sign out")).to_be_visible()


def test_the_login_page_wears_the_bare_shell_with_its_group_stylesheet(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(f"{base_url}/admin/login/")
    wait_for_runtime(page)

    expect(page.locator("aside")).to_have_count(0)
    expect(page.locator("main")).to_have_count(1)
    expect(page.get_by_role("button", name="Sign out")).to_have_count(0)
    sheet = page.locator("link[rel='stylesheet'][href*='(auth)/layout.css']")
    expect(sheet).to_have_count(1)
    assert "/(auth)/layout.css" in (sheet.get_attribute("href") or "")
    served = [
        response
        for response in next_probe.responses
        if "/(auth)/layout.css" in response.url
    ]
    assert [response.status for response in served] == [200]
    assert page.evaluate(
        "() => [...document.styleSheets].some(s => s.href.includes('(auth)/layout.css')"
        " && s.cssRules.length > 0)"
    )


def test_signing_in_swaps_the_bare_shell_for_the_sidebar(
    page: Page, base_url: str, admin_user: User
) -> None:
    page.goto(f"{base_url}/admin/login/")
    wait_for_runtime(page)
    expect(page.locator("aside")).to_have_count(0)

    page.fill("#id_username", "admin")
    page.fill("#id_password", "admin-pass")
    page.get_by_role("button", name="Sign in").click()

    expect(page).to_have_url(f"{base_url}/admin/")
    expect(page.locator("aside")).to_be_visible()
    expect(page.locator("main")).to_have_count(1)


def test_the_logout_page_wears_the_bare_shell(
    page: Page, base_url: str, signed_in: None
) -> None:
    page.goto(f"{base_url}/admin/")
    wait_for_runtime(page)
    expect(page.locator("aside")).to_be_visible()

    page.get_by_role("button", name="Sign out").click()

    expect(page).to_have_url(f"{base_url}/admin/logout/")
    expect(page.get_by_text("You have been signed out.")).to_be_visible()
    expect(page.locator("aside")).to_have_count(0)
    expect(page.locator("main")).to_have_count(1)


def test_signing_out_clears_the_session_and_relocks_the_dashboard(
    page: Page, base_url: str, signed_in: None
) -> None:
    page.goto(f"{base_url}/admin/")
    wait_for_runtime(page)

    page.get_by_role("button", name="Sign out").click()

    expect(page).to_have_url(f"{base_url}/admin/logout/")
    expect(page.get_by_text("You have been signed out.")).to_be_visible()

    page.goto(f"{base_url}/admin/")

    expect(page).to_have_url(LOGIN_URL)
    expect(page.locator("#id_password")).to_be_visible()


def is_panel_poll(request: Request) -> bool:
    return DASHBOARD_PANELS in request.headers.get("x-next-zone", "")


def is_document(request: Request) -> bool:
    return request.resource_type == "document"


def open_ticking_dashboard(page: Page, base_url: str) -> None:
    page.clock.install()
    page.goto(f"{base_url}/admin/")
    wait_for_runtime(page)


def hold_the_next_poll(page: Page, base_url: str) -> HeldRequests:
    polled = hold_requests(page, f"{base_url}/admin/", is_panel_poll)
    with page.expect_request(is_panel_poll):
        page.clock.run_for(5_000)
    return polled


def answer_the_poll_with_the_login(
    page: Page, base_url: str, polled: HeldRequests, probe: PageProbe
) -> None:
    login = f"{base_url}/admin/login/?next=/admin/"
    with (
        page.expect_console_message(lambda message: "400" in message.text),
        page.expect_response(
            lambda response: response.url == login and response.status == 400
        ),
    ):
        polled.release()
    assert probe.bad_responses == [f"400 {login}"]
    assert [entry for entry in probe.console if "400" not in entry] == []
    probe.bad_responses.clear()
    probe.console.clear()


def test_signing_out_wins_over_a_poll_the_ended_session_answers(
    page: Page, base_url: str, signed_in: None, next_probe: PageProbe
) -> None:
    open_ticking_dashboard(page, base_url)
    polled = hold_the_next_poll(page, base_url)
    farewell = hold_requests(page, f"{base_url}/admin/logout/")

    with page.expect_request(f"{base_url}/admin/logout/"):
        page.get_by_role("button", name="Sign out").click()
    answer_the_poll_with_the_login(page, base_url, polled, next_probe)
    farewell.release()

    expect(page.get_by_text("You have been signed out.")).to_be_visible()
    expect(page).to_have_url(f"{base_url}/admin/logout/")
    assert history_entries(page) == ["/admin/", "/admin/logout/"]


def is_deferred_block(request: Request) -> bool:
    return "x-next-boundary" in request.headers


def test_the_activity_totals_load_on_a_request_of_their_own(
    page: Page, base_url: str, signed_in: None, next_probe: PageProbe
) -> None:
    for action in ("change", "change", "add"):
        AdminActivityLog.objects.create(action=action, response_status=302)
    page.goto(f"{base_url}/admin/activity/")
    wait_for_runtime(page)

    totals = page.get_by_role("list", name="Entries per action").get_by_role("listitem")
    expect(totals).to_have_text([re.compile(r"change\s*2"), re.compile(r"add\s*1")])
    expect(page.get_by_text("Counting the entries")).to_have_count(0)
    asked = [
        response.request.method
        for response in next_probe.responses
        if is_deferred_block(response.request)
    ]
    assert asked == ["GET"]


def test_signing_out_wins_over_a_deferred_block_the_ended_session_answers(
    page: Page, base_url: str, signed_in: None
) -> None:
    activity = f"{base_url}/admin/activity/"
    farewell = f"{base_url}/admin/logout/"
    documents: list[str] = []

    def record(request: Request) -> None:
        if is_document(request):
            documents.append(request.url)

    page.on("request", record)
    counting = hold_requests(page, activity, is_deferred_block)
    with page.expect_request(is_deferred_block):
        page.goto(activity)
    wait_for_runtime(page)
    block = page.locator(DEFERRED_BLOCK)
    expect(block).to_have_attribute("data-next-state", "loading")
    expect(block).to_contain_text("Counting the entries")
    page.evaluate(
        "() => document.addEventListener('partial:settled', ({ detail }) => {"
        " if (detail.boundaries.length) console.debug(`block ${detail.status}`) })"
    )

    leaving = hold_requests(page, farewell)
    with page.expect_request(farewell):
        page.get_by_role("button", name="Sign out").click()
    with page.expect_console_message(
        lambda message: message.text == "block dropped", timeout=5_000
    ):
        counting.release()
    leaving.release()

    expect(page.get_by_text("You have been signed out.")).to_be_visible()
    expect(page).to_have_url(farewell)
    assert documents == [activity, farewell]
    assert history_entries(page) == ["/admin/activity/", "/admin/logout/"]


def test_signing_out_drops_the_page_a_link_was_opening(
    page: Page, base_url: str, signed_in: None
) -> None:
    page.goto(f"{base_url}/admin/")
    wait_for_runtime(page)
    books = f"{base_url}/admin/library/book/"
    opening = hold_requests(page, books)
    with page.expect_request(books):
        page.locator("aside").get_by_role("link", name="Books").click()

    farewell = hold_requests(page, f"{base_url}/admin/logout/")
    with (
        page.expect_request(f"{base_url}/admin/logout/"),
        page.expect_event(
            "requestfailed", lambda failed: failed.url == books, timeout=5_000
        ),
    ):
        page.get_by_role("button", name="Sign out").click()
    opening.release()
    farewell.release()

    expect(page.get_by_text("You have been signed out.")).to_be_visible()
    expect(page).to_have_url(f"{base_url}/admin/logout/")
    assert history_entries(page) == ["/admin/", "/admin/logout/"]


def test_a_native_link_wins_over_a_poll_the_ended_session_answers(
    page: Page, base_url: str, signed_in: None, next_probe: PageProbe
) -> None:
    open_ticking_dashboard(page, base_url)
    Session.objects.all().delete()
    polled = hold_the_next_poll(page, base_url)
    books = f"{base_url}/admin/library/book/"
    opening = hold_requests(page, books, is_document)
    link = page.locator("aside").get_by_role("link", name="Books")
    link.evaluate("element => element.setAttribute('data-next-router', 'off')")

    with page.expect_request(books):
        link.click(no_wait_after=True)
    answer_the_poll_with_the_login(page, base_url, polled, next_probe)
    opening.release()

    expect(page.get_by_role("button", name="Sign in")).to_be_visible()
    login = "/admin/login/?next=/admin/library/book/"
    expect(page).to_have_url(f"{base_url}{login}")
    assert history_entries(page) == ["/admin/", login]


def test_a_poll_after_the_session_ended_lands_on_the_login_of_the_page(
    page: Page, base_url: str, signed_in: None, next_probe: PageProbe
) -> None:
    open_ticking_dashboard(page, base_url)
    Session.objects.all().delete()

    polled = hold_the_next_poll(page, base_url)
    answer_the_poll_with_the_login(page, base_url, polled, next_probe)

    expect(page.get_by_role("button", name="Sign in")).to_be_visible()
    login = "/admin/login/?next=/admin/"
    expect(page).to_have_url(f"{base_url}{login}")
    assert history_entries(page) == ["/admin/", login]


def test_a_save_after_the_session_ended_asks_the_login_page_once(
    page: Page, base_url: str, signed_in: None, book: Book, next_probe: PageProbe
) -> None:
    open_change_page(page, base_url, book)
    Session.objects.all().delete()

    page.fill("#id_book_title", "Retitled")
    page.get_by_role("button", name="Save", exact=True).first.click()

    expect(page.get_by_role("button", name="Sign in")).to_be_visible()
    login = f"{base_url}/admin/login/?next=/admin/library/book/{book.pk}/change/"
    expect(page).to_have_url(login)
    asked = [
        (response.url, response.request.resource_type)
        for response in next_probe.responses
        if LOGIN_URL.search(response.url)
    ]
    assert asked == [(login, "document")]
    book.refresh_from_db()
    assert book.title == "Book"


def test_the_activity_feed_of_another_app_opens_inside_the_admin_shell(
    page: Page, base_url: str, signed_in: None
) -> None:
    page.goto(f"{base_url}/admin/")
    wait_for_runtime(page)

    page.get_by_role("link", name="Activity feed").click()

    expect(page).to_have_url(f"{base_url}/admin/activity/")
    expect(page.get_by_role("heading", name="Activity", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Books")).to_be_visible()

    page.get_by_role("button", name="Sign out").click()

    expect(page).to_have_url(f"{base_url}/admin/logout/")
    expect(page.get_by_text("You have been signed out.")).to_be_visible()


def test_the_history_page_names_its_object(
    page: Page, base_url: str, signed_in: None, book: Book
) -> None:
    page.goto(f"{base_url}/admin/library/book/{book.pk}/history/")
    wait_for_runtime(page)

    expect(page).to_have_title("Books · next.dj admin")
    expect(page.get_by_role("heading", name="History", exact=True)).to_be_visible()
    expect(page.get_by_text("No history yet")).to_be_visible()
    expect(
        page.get_by_role("navigation", name="Breadcrumb").get_by_role(
            "link", name="History"
        )
    ).to_have_attribute("href", f"/admin/library/book/{book.pk}/history/")


def test_the_header_checkbox_drives_every_row_checkbox(
    page: Page, base_url: str, signed_in: None, demo_data: None, next_probe: PageProbe
) -> None:
    page.goto(f"{base_url}/admin/library/book/")
    wait_for_runtime(page)

    expect(page.locator(ROW_BOXES)).to_have_count(12)
    expect(page.locator(CHECKED_BOXES)).to_have_count(0)

    seen = request_baseline(page, next_probe)
    page.locator(BULK_TOGGLE).check()

    expect(page.locator(CHECKED_BOXES)).to_have_count(12)

    page.locator(BULK_TOGGLE).uncheck()

    expect(page.locator(CHECKED_BOXES)).to_have_count(0)
    expect_no_partial_request(page, next_probe, seen)


def test_applying_a_bulk_action_publishes_the_whole_selection(
    page: Page, base_url: str, signed_in: None, make_book: Callable[..., Book]
) -> None:
    for title in ("Alpha", "Beta", "Gamma"):
        make_book(title, status=Book.DRAFT)
    page.goto(f"{base_url}/admin/library/book/")
    wait_for_runtime(page)
    expect(page.locator(STATUS_CELLS)).to_have_text(["Draft"] * 3)

    page.locator(BULK_TOGGLE).check()
    expect(page.locator(CHECKED_BOXES)).to_have_count(3)
    page.select_option("#bulk-action-select", "mark_as_published")
    page.get_by_role("button", name="Apply").click()

    expect(page.get_by_text("3 book(s) marked as published.")).to_be_visible()
    expect(page.locator(STATUS_CELLS)).to_have_text(["Published"] * 3)
    assert Book.objects.filter(status=Book.DRAFT).count() == 0


def test_a_bulk_action_returns_to_the_filtered_changelist(
    page: Page, base_url: str, signed_in: None, make_book: Callable[..., Book]
) -> None:
    for title in ("Alpha", "Beta"):
        make_book(title, status=Book.DRAFT)
    make_book("Delta", status=Book.PUBLISHED)
    filtered = f"{base_url}/admin/library/book/?status__exact=draft"
    page.goto(filtered)
    wait_for_runtime(page)
    expect(page.locator(STATUS_CELLS)).to_have_text(["Draft"] * 2)

    page.locator(BULK_TOGGLE).check()
    page.select_option("#bulk-action-select", "mark_as_published")
    page.get_by_role("button", name="Apply").click()

    expect(page.locator(STATUS_CELLS)).to_have_count(0)
    expect(page).to_have_url(filtered)
    assert Book.objects.filter(status=Book.DRAFT).count() == 0


def test_saving_one_inline_row_leaves_its_neighbours_untouched(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
    next_probe: PageProbe,
) -> None:
    book, first, second = book_with_two_chapters
    open_change_page(page, base_url, book)
    expect(page.locator(COUNT_BADGE)).to_have_text("2 saved")

    page.evaluate(TAG_ROW, first.pk)
    inline_row(page, first.pk).locator(f"#id_chapter_{first.pk}_title").fill("Typed")
    page.fill("#id_book_title", "Retitled but unsaved")

    page.evaluate(TAG_ROW, second.pk)
    inline_row(page, second.pk).locator(f"#id_chapter_{second.pk}_title").fill(
        "Rising action"
    )
    inline_row(page, second.pk).get_by_role("button", name="Save").click()
    page.wait_for_function(ROW_WAS_REPLACED, arg=second.pk)

    expect(
        inline_row(page, second.pk).locator(f"#id_chapter_{second.pk}_title")
    ).to_have_value("Rising action")
    assert page.evaluate(READ_ROW_TAG, first.pk) is True
    expect(
        inline_row(page, first.pk).locator(f"#id_chapter_{first.pk}_title")
    ).to_have_value("Typed")
    expect(page.locator("#id_book_title")).to_have_value("Retitled but unsaved")
    expect(page.locator(COUNT_BADGE)).to_have_text("2 saved")

    second.refresh_from_db()
    first.refresh_from_db()
    book.refresh_from_db()
    assert second.title == "Rising action"
    assert first.title == "Intro"
    assert book.title == "Book"

    saves = [
        response
        for response in next_probe.partial_requests()
        if is_save(response.request)
    ]
    assert [response.status for response in saves] == [200]


def test_an_empty_inline_title_is_marked_and_never_saved(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, _first, second = book_with_two_chapters
    open_change_page(page, base_url, book)
    sent: list[bool] = []
    page.on("request", lambda request: sent.append(is_save(request)))

    row = inline_row(page, second.pk)
    title = row.locator(f"#id_chapter_{second.pk}_title")
    title.fill("")
    row.get_by_role("button", name="Save").click()

    expect(row.get_by_text(REQUIRED_ERROR)).to_be_visible()
    assert title.evaluate("element => element.validity.valueMissing") is True
    assert not any(sent)
    second.refresh_from_db()
    assert second.title == "Rising"


def test_each_row_left_empty_shows_its_own_error(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, first, second = book_with_two_chapters
    open_change_page(page, base_url, book)
    first_error = inline_row(page, first.pk).get_by_text(REQUIRED_ERROR)
    second_error = inline_row(page, second.pk).get_by_text(REQUIRED_ERROR)

    title = page.locator(f"#id_chapter_{second.pk}_title")
    title.fill("")
    title.blur()
    expect(second_error).to_be_visible()
    assert first_error.count() == 0

    title = page.locator(f"#id_chapter_{first.pk}_title")
    title.fill("")
    title.blur()
    expect(first_error).to_be_visible()
    assert second_error.count() == 1


def test_text_typed_into_a_row_stays_with_its_record_when_another_replaces_a_row(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, first, second = book_with_two_chapters
    open_change_page(page, base_url, book)
    deleted = first.pk
    typed = inline_row(page, deleted).locator(f"#id_chapter_{deleted}_title")
    kept = inline_row(page, second.pk).locator(f"#id_chapter_{second.pk}_title")
    held = hold_save_without_title(page, page.locator("#id_book_title"), page)

    typed.fill("Intro, revised")
    seen = applied_count(page)
    kept.fill("Rising, revised")
    wait_for_apply(page, seen)
    first.delete()
    added = Chapter.objects.create(book=book, number=1, title="Prologue")
    seen = applied_count(page)
    held.release()
    wait_for_apply(page, seen)

    expect(inline_row(page, deleted)).to_have_count(0)
    replacement = inline_row(page, added.pk)
    expect(replacement.locator(f"#id_chapter_{added.pk}_title")).to_have_value(
        "Prologue"
    )
    expect(kept).to_have_value("Rising, revised")
    for pk in (added.pk, second.pk):
        with page.expect_response(lambda response: is_save(response.request)):
            inline_row(page, pk).get_by_role("button", name="Save").click()

    assert list(book.chapters.values_list("pk", "title")) == [
        (added.pk, "Prologue"),
        (second.pk, "Rising, revised"),
    ]


def test_a_late_refusal_of_the_book_stays_out_of_the_chapter_editor(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, *_ = book_with_two_chapters
    open_change_page(page, base_url, book)
    held = hold_save_without_title(page, page.locator("#id_book_title"), page)
    dialog = submit_new_chapter(page)

    seen = applied_count(page)
    held.release()
    wait_for_apply(page, seen)

    expect(page.get_by_text(REQUIRED_ERROR)).to_have_count(1)
    assert dialog.get_by_text(REQUIRED_ERROR).count() == 0
    assert dialog.locator("#id_book_title").count() == 0
    expect(dialog.locator("#id_chapter_title")).to_have_value("Climax")


def test_a_refused_chapter_of_a_closed_layer_leaves_the_book_editor(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, *_ = book_with_two_chapters
    open_change_page(page, base_url, book)
    page.fill("#id_book_title", "Retitled but unsaved")
    dialog = submit_new_chapter(page)
    title = dialog.locator("#id_chapter_title")
    held = hold_save_without_title(page, title, dialog)
    page.keyboard.press("Escape")
    expect(page.locator(DIALOG)).to_have_count(0)

    seen = applied_count(page)
    held.release()
    wait_for_apply(page, seen)

    expect(page.locator("#id_book_title")).to_have_value("Retitled but unsaved")
    assert page.locator("#id_chapter_title").count() == 0


def test_a_server_rejected_row_re_renders_alone_with_its_error(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, first, second = book_with_two_chapters
    open_change_page(page, base_url, book)

    page.evaluate(TAG_ROW, first.pk)
    page.fill("#id_book_title", "Retitled but unsaved")
    inline_row(page, first.pk).locator(f"#id_chapter_{first.pk}_title").fill("Typed")

    row = inline_row(page, second.pk)
    row.evaluate("element => { element.noValidate = true; }")
    row.locator(f"#id_chapter_{second.pk}_title").fill("")
    row.get_by_role("button", name="Save").click()

    expect(inline_row(page, second.pk).get_by_text(REQUIRED_ERROR)).to_be_visible()
    expect(inline_row(page, first.pk).get_by_text(REQUIRED_ERROR)).to_have_count(0)
    assert page.evaluate(READ_ROW_TAG, first.pk) is True
    expect(
        inline_row(page, first.pk).locator(f"#id_chapter_{first.pk}_title")
    ).to_have_value("Typed")
    expect(page.locator("#id_book_title")).to_have_value("Retitled but unsaved")
    expect(page.locator(COUNT_BADGE)).to_have_text("2 saved")

    second.refresh_from_db()
    assert second.title == "Rising"


def test_adding_a_chapter_opens_its_editor_in_a_real_modal(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, first, _second = book_with_two_chapters
    open_change_page(page, base_url, book)
    page.evaluate(TAG_ROW, first.pk)
    expect(page.locator(DIALOG)).to_have_count(0)

    dialog = submit_new_chapter(page)

    expect(dialog.get_by_role("button", name="Discard")).to_be_visible()
    assert dialog.evaluate("element => element.open") is True
    assert dialog.evaluate("element => element.matches(':modal')") is True

    chapter = Chapter.objects.get(book=book, number=3)
    assert chapter.title == "Climax"
    expect(dialog.locator("#id_chapter_title")).to_have_value("Climax")
    expect(page.locator(COUNT_BADGE)).to_have_text("3 saved")
    assert page.evaluate(READ_ROW_TAG, first.pk) is True


def test_the_layered_editor_keeps_its_own_field_ids(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, *_ = book_with_two_chapters
    open_change_page(page, base_url, book)
    page.fill("#id_book_title", "Retitled but unsaved")

    dialog = submit_new_chapter(page)

    assert page.evaluate(COUNT_IDS) == 0
    expect(page.locator("#id_chapter_title")).to_have_count(1)
    dialog.locator("label[for='id_chapter_title']").click()

    expect(dialog.locator("#id_chapter_title")).to_be_focused()
    expect(page.locator("#id_book_title")).to_have_value("Retitled but unsaved")


def test_a_duplicate_chapter_number_answers_with_a_row_error(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
    next_probe: PageProbe,
) -> None:
    book, first, _second = book_with_two_chapters
    open_change_page(page, base_url, book)

    add_form = add_row_form(page)
    add_form.locator("#id_chapter_add_number").fill(str(first.number))
    add_form.locator("#id_chapter_add_title").fill("Dupe")
    add_form.locator("#id_chapter_add_word_count").fill("10")
    add_form.get_by_role("button", name="Add chapter").click()

    expect(add_row_form(page).get_by_text(DUPLICATE_ERROR)).to_be_visible()
    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator(COUNT_BADGE)).to_have_text("2 saved")
    posts = [
        response
        for response in next_probe.partial_requests()
        if response.request.method == "POST"
    ]
    assert [response.status for response in posts] == [200]
    assert Chapter.objects.filter(book=book).count() == 2


def test_discard_dismisses_the_editor_layer(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, *_ = book_with_two_chapters
    open_change_page(page, base_url, book)
    expect(page.get_by_role("button", name="Discard")).to_be_hidden()

    dialog = submit_new_chapter(page)

    dialog.get_by_role("button", name="Discard").click()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator(COUNT_BADGE)).to_have_text("3 saved")
    expect(page).to_have_url(f"{base_url}/admin/library/book/{book.pk}/change/")


def test_a_click_outside_the_editor_layer_dismisses_it(
    page: Page,
    base_url: str,
    signed_in: None,
    book_with_two_chapters: tuple[Book, Chapter, Chapter],
) -> None:
    book, first, _second = book_with_two_chapters
    open_change_page(page, base_url, book)
    page.evaluate(TAG_ROW, first.pk)

    dialog = submit_new_chapter(page)
    dialog.click(position={"x": 2, "y": 2})

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator(COUNT_BADGE)).to_have_text("3 saved")
    assert page.evaluate(READ_ROW_TAG, first.pk) is True
    assert Chapter.objects.filter(book=book, number=3).count() == 1
