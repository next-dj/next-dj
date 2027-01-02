import re

import pytest
from access.models import AccessRequest, AuditEntry
from access.services import SELF_APPROVAL
from e2e_support.browser import (
    PageProbe,
    applied_count,
    assert_same_document,
    hold_requests,
    mark_document,
    wait_for_apply,
    wait_for_chunk,
    wait_for_runtime,
)
from playwright.sync_api import Locator, Page, expect


pytestmark = pytest.mark.e2e

DIALOG = "dialog[data-next-dialog]"
REQUEST_LIST = "[data-next-zone='request-list']"
TOTALS_ZONE = "[data-next-zone='audit-totals']"
TOTALS = "[data-audit-totals]"
LOG_ROWS = "[data-next-zone='audit-rows'] tr"
POLICY = "input[name='policy_acknowledged']"
EMAIL_ERROR = "Enter a valid email address."
REQUIRED_ERROR = "This field is required."
APPROVER = "#id_approver_email"


def open_wizard(page: Page) -> Locator:
    seen = applied_count(page)
    page.get_by_role("link", name="Start request", exact=True).click()
    dialog = page.locator(DIALOG)
    expect(dialog).to_have_count(1)
    wait_for_apply(page, seen)
    wait_for_chunk(page, "forms")
    expect(dialog.locator("#id_full_name")).to_be_visible()
    return dialog


def blur_and_settle(page: Page, field: Locator) -> None:
    seen = applied_count(page)
    field.blur()
    wait_for_apply(page, seen)


def fill_field(page: Page, dialog: Locator, field: str, value: str) -> None:
    dialog.locator(field).fill(value)
    blur_and_settle(page, dialog.locator(field))


def fill_identity(page: Page, dialog: Locator) -> None:
    fill_field(page, dialog, "#id_full_name", "Ada Lovelace")
    fill_field(page, dialog, "#id_email", "ada@example.com")
    fill_field(page, dialog, "#id_team", "Computing")


def expiry(dialog: Locator) -> Locator:
    return dialog.get_by_role("group", name="Expires in days")


def expiry_option(dialog: Locator, label: str) -> Locator:
    return expiry(dialog).get_by_role("radio", name=label, exact=True)


def choose_expiry(dialog: Locator, label: str) -> None:
    expiry(dialog).get_by_text(label, exact=True).click()


def fill_scope_text(page: Page, dialog: Locator) -> None:
    fill_field(page, dialog, "#id_project_slug", "engine")
    fill_field(page, dialog, "#id_reason", "Need read access for analysis.")


def fill_scope(page: Page, dialog: Locator) -> None:
    fill_scope_text(page, dialog)
    choose_expiry(dialog, "14 days")
    blur_and_settle(page, expiry_option(dialog, "14 days"))


def section(dialog: Locator, step: str) -> Locator:
    return dialog.locator(f"[data-step-section='{step}']")


def progress(dialog: Locator, step: str) -> Locator:
    return dialog.locator(f"[data-step='{step}']")


def drain_expected_denial(probe: PageProbe, url: str) -> None:
    assert probe.bad_responses == [f"403 {url}"]
    assert [entry for entry in probe.console if "403 (Forbidden)" not in entry] == []
    probe.bad_responses.clear()
    probe.console.clear()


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


def test_the_opener_shows_a_real_modal_dialog_without_a_reload(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    mark_document(page)

    dialog = open_wizard(page)

    assert dialog.evaluate("element => element.open") is True
    assert dialog.evaluate("element => element.matches(':modal')") is True
    assert_same_document(page)
    expect(page).to_have_url(f"{base_url}/request/identity/")
    expect(section(dialog, "identity")).to_have_attribute("data-state", "active")
    expect(progress(dialog, "identity")).to_have_attribute("data-status", "current")


def test_a_bad_email_blur_marks_only_that_field(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    dialog = open_wizard(page)

    fill_field(page, dialog, "#id_email", "not-an-email")

    expect(dialog.locator("div:has(> #id_email)")).to_contain_text(EMAIL_ERROR)
    expect(dialog.get_by_text(REQUIRED_ERROR)).to_have_count(0)
    expect(section(dialog, "identity")).to_have_attribute("data-state", "errors")
    assert dialog.evaluate("element => element.open") is True

    probes = [
        response
        for response in next_probe.partial_requests()
        if response.request.headers.get("x-next-validate") == "email"
    ]
    assert [response.status for response in probes] == [200]
    assert AccessRequest.objects.count() == 0


def test_walking_every_step_closes_the_dialog_and_refreshes_the_list(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    mark_document(page)
    expect(page.locator(f"{REQUEST_LIST} li")).to_have_count(0)

    dialog = open_wizard(page)
    fill_field(page, dialog, "#id_email", "nope")
    expect(dialog.get_by_text(EMAIL_ERROR)).to_be_visible()

    fill_identity(page, dialog)
    expect(dialog.get_by_text(EMAIL_ERROR)).to_have_count(0)
    dialog.get_by_role("button", name="Continue").click()

    expect(section(dialog, "scope")).to_have_attribute("data-state", "active")
    expect(progress(dialog, "identity")).to_have_attribute("data-status", "saved")
    expect(section(dialog, "identity")).to_contain_text("Ada Lovelace")
    assert dialog.evaluate("element => element.open") is True

    fill_scope(page, dialog)
    dialog.get_by_role("button", name="Continue").click()

    expect(section(dialog, "approval")).to_have_attribute("data-state", "active")
    expect(progress(dialog, "scope")).to_have_attribute("data-status", "saved")
    expect(dialog.get_by_text("Confirm and submit")).to_be_visible()

    fill_field(page, dialog, APPROVER, "grace@example.com")
    dialog.get_by_role("button", name="Submit request").click()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator("[data-next-toast='success']")).to_have_text(
        "Access request submitted"
    )
    expect(page.locator(f"{REQUEST_LIST} li")).to_have_count(1)
    expect(page.locator(REQUEST_LIST)).to_contain_text("ada@example.com")
    expect(page).to_have_url(f"{base_url}/")
    assert_same_document(page)

    access_request = AccessRequest.objects.get()
    assert access_request.email == "ada@example.com"
    assert access_request.expires_in_days == 14
    expect(page.locator(f"[data-next-key='{access_request.pk}']")).to_have_count(1)


def test_a_second_quick_choice_outlives_the_blur_answer_of_the_first(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    dialog = open_wizard(page)
    fill_identity(page, dialog)
    dialog.get_by_role("button", name="Continue").click()
    expect(section(dialog, "scope")).to_have_attribute("data-state", "active")
    fill_scope_text(page, dialog)

    probe = hold_requests(page, "**/_next/form/**")
    choose_expiry(dialog, "7 days")
    with page.expect_request("**/_next/form/**") as blurred:
        choose_expiry(dialog, "30 days")
    assert blurred.value.headers["x-next-validate"] == "expires_in_days"
    expect(expiry_option(dialog, "30 days")).to_be_checked()

    seen = applied_count(page)
    probe.release()
    wait_for_apply(page, seen)

    expect(expiry_option(dialog, "30 days")).to_be_checked()
    expect(expiry_option(dialog, "7 days")).not_to_be_checked()
    dialog.get_by_role("button", name="Continue").click()

    expect(section(dialog, "approval")).to_have_attribute("data-state", "active")
    fill_field(page, dialog, APPROVER, "grace@example.com")
    dialog.get_by_role("button", name="Submit request").click()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator(f"{REQUEST_LIST} li")).to_have_count(1)
    assert AccessRequest.objects.get().expires_in_days == 30


def test_a_self_approval_is_refused_in_place_and_a_corrected_approver_files_it(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    mark_document(page)
    dialog = open_wizard(page)
    fill_identity(page, dialog)
    dialog.get_by_role("button", name="Continue").click()
    expect(section(dialog, "scope")).to_have_attribute("data-state", "active")
    fill_scope(page, dialog)
    dialog.get_by_role("button", name="Continue").click()
    expect(section(dialog, "approval")).to_have_attribute("data-state", "active")

    fill_field(page, dialog, APPROVER, "ada@example.com")
    seen = applied_count(page)
    dialog.get_by_role("button", name="Submit request").click()
    wait_for_apply(page, seen)

    expect(section(dialog, "approval")).to_have_attribute("data-state", "errors")
    expect(section(dialog, "approval")).to_contain_text(SELF_APPROVAL)
    expect(dialog.locator(APPROVER)).to_have_value("ada@example.com")
    expect(progress(dialog, "identity")).to_have_attribute("data-status", "saved")
    expect(progress(dialog, "scope")).to_have_attribute("data-status", "saved")
    expect(page.locator("[data-next-toast]")).to_have_count(0)
    assert dialog.evaluate("element => element.open") is True
    assert AccessRequest.objects.count() == 0

    fill_field(page, dialog, APPROVER, "grace@example.com")
    dialog.get_by_role("button", name="Submit request").click()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator("[data-next-toast='success']")).to_have_text(
        "Access request submitted"
    )
    expect(page.locator(f"{REQUEST_LIST} li")).to_have_count(1)
    assert_same_document(page)
    filed = AccessRequest.objects.get()
    assert filed.email == "ada@example.com"
    assert filed.approver_email == "grace@example.com"


def advance(dialog: Locator, step: str) -> None:
    dialog.get_by_role("button", name="Continue").click()
    expect(section(dialog, step)).to_have_attribute("data-state", "active")


def test_back_walks_the_steps_of_the_modal_wizard_and_then_closes_it(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    mark_document(page)
    dialog = open_wizard(page)
    fill_identity(page, dialog)
    advance(dialog, "scope")
    expect(page).to_have_url(f"{base_url}/request/scope/")
    fill_scope(page, dialog)
    advance(dialog, "approval")
    expect(page).to_have_url(f"{base_url}/request/approval/")

    page.go_back()

    expect(page).to_have_url(f"{base_url}/request/scope/")
    expect(dialog.locator("#id_project_slug")).to_have_value("engine")
    expect(expiry_option(dialog, "14 days")).to_be_checked()

    page.go_back()

    expect(page).to_have_url(f"{base_url}/request/identity/")
    expect(dialog.locator("#id_full_name")).to_have_value("Ada Lovelace")

    page.go_back()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_url(f"{base_url}/")
    assert_same_document(page)
    assert AccessRequest.objects.count() == 0


def test_the_wizard_opened_as_a_page_ends_on_the_trail_of_the_request(
    page: Page, base_url: str
) -> None:
    page.goto(f"{base_url}/request/identity/")
    wait_for_runtime(page)
    wizard = page.locator("body")
    fill_identity(page, wizard)
    advance(wizard, "scope")
    fill_scope(page, wizard)
    advance(wizard, "approval")
    fill_field(page, wizard, APPROVER, "grace@example.com")

    page.get_by_role("button", name="Submit request").click()

    expect(page).to_have_url(re.compile(r"/request/\d+/audit/\?just=1$"))
    filed = AccessRequest.objects.get()
    assert page.url == f"{base_url}/request/{filed.pk}/audit/?just=1"


def open_wizard_over_its_own_page(page: Page, base_url: str) -> Locator:
    page.goto(f"{base_url}/request/identity/")
    wait_for_runtime(page)
    mark_document(page)
    return open_wizard(page)


def test_the_modal_over_its_own_page_files_and_closes_without_a_redirect(
    page: Page, base_url: str
) -> None:
    dialog = open_wizard_over_its_own_page(page, base_url)
    fill_identity(page, dialog)
    advance(dialog, "scope")
    fill_scope(page, dialog)
    advance(dialog, "approval")
    fill_field(page, dialog, APPROVER, "grace@example.com")

    dialog.get_by_role("button", name="Submit request").click()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator("[data-next-toast='success']")).to_have_text(
        "Access request submitted"
    )
    expect(page).to_have_url(f"{base_url}/request/identity/")
    expect(page.locator("[data-step-section='identity']")).to_have_attribute(
        "data-state", "active"
    )
    assert_same_document(page)
    assert AccessRequest.objects.count() == 1


def test_back_closes_the_modal_over_its_own_page(page: Page, base_url: str) -> None:
    open_wizard_over_its_own_page(page, base_url)
    expect(page).to_have_url(f"{base_url}/request/identity/")

    page.go_back()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_url(f"{base_url}/request/identity/")
    assert_same_document(page)


def test_escape_on_the_third_step_gives_back_the_address_and_title_of_the_host(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    title = page.title()
    dialog = open_wizard(page)
    fill_identity(page, dialog)
    advance(dialog, "scope")
    fill_scope(page, dialog)
    advance(dialog, "approval")
    expect(page).to_have_url(f"{base_url}/request/approval/")

    page.keyboard.press("Escape")

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_url(f"{base_url}/")
    expect(page).to_have_title(title)
    assert AccessRequest.objects.count() == 0


def test_escape_dismisses_the_dialog_and_restores_the_url(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    open_wizard(page)
    expect(page).to_have_url(f"{base_url}/request/identity/")

    page.keyboard.press("Escape")

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_url(f"{base_url}/")
    expect(page.locator(f"{REQUEST_LIST} li")).to_have_count(0)
    assert AccessRequest.objects.count() == 0


def test_a_backdrop_click_dismisses_the_dialog(page: Page, base_url: str) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    dialog = open_wizard(page)

    dialog.click(position={"x": 2, "y": 2})

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_url(f"{base_url}/")


def test_an_unacknowledged_step_is_denied_and_keeps_the_dialog_open(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    dialog = open_wizard(page)
    fill_identity(page, dialog)

    policy = dialog.locator(POLICY)
    policy.uncheck()
    expect(policy).not_to_be_checked()

    blur_and_settle(page, policy)
    expect(policy).not_to_be_checked()

    fill_field(page, dialog, "#id_team", "Analytics")
    expect(policy).not_to_be_checked()
    expect(dialog.locator("#id_team")).to_have_value("Analytics")

    with (
        page.expect_console_message(lambda message: "403" in message.text),
        page.expect_response(
            lambda response: (
                response.request.method == "POST" and response.status == 403
            )
        ) as denial,
    ):
        dialog.get_by_role("button", name="Continue").click()

    drain_expected_denial(next_probe, denial.value.url)
    expect(dialog).to_have_count(1)
    expect(section(dialog, "identity")).to_have_attribute("data-state", "active")
    expect(section(dialog, "scope")).to_have_attribute("data-state", "pending")
    assert AccessRequest.objects.count() == 0

    page.goto(f"{base_url}/request/scope/")
    expect(page.locator("[data-step-section='identity']")).to_have_attribute(
        "data-state", "pending"
    )


def test_the_totals_stay_a_skeleton_until_they_scroll_into_view(
    page: Page, base_url: str
) -> None:
    AuditEntry.objects.create(
        source=AuditEntry.SOURCE_BACKEND,
        kind=AuditEntry.KIND_DISPATCHED,
        action_name="access_request_wizard",
        step="identity",
        response_status=302,
    )
    page.set_viewport_size({"width": 1024, "height": 160})
    page.goto(f"{base_url}/admin/audit/")
    wait_for_runtime(page)

    expect(page.locator(LOG_ROWS)).to_have_count(1)
    expect(page.locator("[data-audit-skeleton]")).to_be_visible()
    expect(page.locator(TOTALS)).to_have_count(0)

    seen = applied_count(page)
    page.locator(TOTALS_ZONE).scroll_into_view_if_needed()
    wait_for_apply(page, seen)

    expect(page.locator(TOTALS)).to_contain_text(re.compile(r"Backend rows\s+1\s"))
    expect(page.locator(TOTALS)).to_contain_text(re.compile(r"Signal rows\s+0\s"))
    expect(page.locator("[data-audit-skeleton]")).to_have_count(0)


def test_the_kind_filter_narrows_the_log_and_its_totals_in_place(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    for kind in (AuditEntry.KIND_DISPATCHED, AuditEntry.KIND_VALIDATION_FAILED):
        AuditEntry.objects.create(
            source=AuditEntry.SOURCE_BACKEND,
            kind=kind,
            action_name="access_request_wizard",
            step="identity",
            response_status=302,
        )
    page.goto(f"{base_url}/admin/audit/")
    wait_for_runtime(page)
    expect(page.locator(LOG_ROWS)).to_have_count(2)
    expect(page.locator(TOTALS)).to_contain_text(re.compile(r"Backend rows\s+2\s"))
    mark_document(page)

    seen = applied_count(page)
    page.locator("#kind-filter").select_option("validation_failed")
    wait_for_apply(page, seen)

    expect(page.locator(LOG_ROWS)).to_have_count(1)
    expect(page.locator(LOG_ROWS)).to_have_attribute("data-kind", "validation_failed")
    expect(page.locator(TOTALS)).to_contain_text(re.compile(r"Backend rows\s+1\s"))
    expect(page).to_have_url(f"{base_url}/admin/audit/?kind=validation_failed")
    filtered = next_probe.partial_requests(zone="audit-rows")[-1]
    assert "kind=validation_failed" in filtered.url
    assert_same_document(page)
