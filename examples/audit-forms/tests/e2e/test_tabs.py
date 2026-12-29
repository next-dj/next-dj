import pytest
from access.models import AccessRequest
from e2e_support.browser import (
    PageProbe,
    applied_count,
    wait_for_apply,
    wait_for_chunk,
    wait_for_runtime,
)
from playwright.sync_api import Locator, Page, expect


pytestmark = pytest.mark.e2e

DIALOG = "dialog[data-next-dialog]"
CHANGED = "Your earlier answers have changed since this page was opened."
NOT_SENT = "No confirmation came back."
ACTION_URL = "**/_next/form/**"


def section(scope: Page | Locator, step: str) -> Locator:
    return scope.locator(f"[data-step-section='{step}']")


def fill_field(page: Page, scope: Page | Locator, field: str, value: str) -> None:
    scope.locator(field).fill(value)
    seen = applied_count(page)
    scope.locator(field).blur()
    wait_for_apply(page, seen)


def fill_identity(page: Page, scope: Page | Locator, team: str) -> None:
    wait_for_chunk(page, "forms")
    fill_field(page, scope, "#id_full_name", "Ada Lovelace")
    fill_field(page, scope, "#id_email", "ada@example.com")
    fill_field(page, scope, "#id_team", team)


def submit_identity(page: Page, scope: Page | Locator, team: str) -> None:
    fill_identity(page, scope, team)
    scope.get_by_role("button", name="Continue").click()
    expect(section(scope, "scope")).to_have_attribute("data-state", "active")


def submit_scope(page: Page, scope: Page | Locator) -> None:
    fill_field(page, scope, "#id_project_slug", "engine")
    fill_field(page, scope, "#id_reason", "Need read access for analysis.")
    seen = applied_count(page)
    scope.get_by_role("group", name="Expires in days").get_by_text("14 days").click()
    scope.get_by_role("radio", name="14 days", exact=True).blur()
    wait_for_apply(page, seen)
    scope.get_by_role("button", name="Continue").click()
    expect(section(scope, "approval")).to_have_attribute("data-state", "active")


def test_an_answer_changed_in_another_tab_is_shown_before_it_is_filed(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    page.get_by_role("link", name="Start request", exact=True).click()
    dialog = page.locator(DIALOG)
    expect(dialog.locator("#id_full_name")).to_be_visible()
    submit_identity(page, dialog, "Computing")
    submit_scope(page, dialog)
    fill_field(page, dialog, "#id_approver_email", "grace@example.com")
    expect(section(dialog, "approval")).to_contain_text("Computing")

    other = page.context.new_page()
    other.goto(f"{base_url}/request/identity/")
    wait_for_runtime(other)
    other.locator("#id_team").fill("Analytics")
    with other.expect_response(ACTION_URL):
        other.locator("#id_team").blur()
    other.get_by_role("button", name="Continue").click()
    expect(section(other, "scope")).to_have_attribute("data-state", "active")

    dialog.get_by_role("button", name="Submit request").click()

    expect(dialog.get_by_role("alert").filter(has_text=CHANGED)).to_be_visible()
    expect(section(dialog, "approval")).to_contain_text("Analytics")
    expect(dialog.locator("#id_approver_email")).to_have_value("grace@example.com")
    expect(dialog.get_by_text(NOT_SENT)).to_be_hidden()
    assert AccessRequest.objects.count() == 0

    dialog.get_by_role("button", name="Submit request").click()

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator("[data-next-toast='success']")).to_have_text(
        "Access request submitted"
    )
    assert AccessRequest.objects.get().team == "Analytics"


def test_a_submission_that_never_arrives_says_so_until_one_does(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(f"{base_url}/request/identity/")
    wait_for_runtime(page)
    fill_identity(page, page, "Computing")
    expect(page.get_by_text(NOT_SENT)).to_be_hidden()
    page.route(ACTION_URL, lambda route: route.abort())

    with page.expect_event("requestfailed"):
        page.get_by_role("button", name="Continue").click()

    expect(page.get_by_role("alert").filter(has_text=NOT_SENT)).to_be_visible()
    expect(section(page, "identity")).to_have_attribute("data-state", "active")
    assert AccessRequest.objects.count() == 0

    page.unroute(ACTION_URL)
    next_probe.console.clear()
    next_probe.failed_requests.clear()
    page.get_by_role("button", name="Continue").click()

    expect(section(page, "scope")).to_have_attribute("data-state", "active")
    expect(page.get_by_text(NOT_SENT)).to_be_hidden()
