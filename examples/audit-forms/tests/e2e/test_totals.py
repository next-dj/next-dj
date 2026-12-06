import pytest
from access.models import AuditEntry
from e2e_support.browser import (
    PageProbe,
    assert_same_document,
    mark_document,
    request_baseline,
    wait_for_runtime,
)
from playwright.sync_api import Locator, Page, expect


pytestmark = pytest.mark.e2e

TOTALS = "[data-audit-totals]"
ZONE = "[data-next-zone='audit-totals']"


def write_row(source: str) -> None:
    AuditEntry.objects.create(
        action_name="access_request_wizard",
        kind=AuditEntry.KIND_DISPATCHED,
        source=source,
        response_status=302,
    )


@pytest.fixture()
def split_log() -> None:
    for source in (AuditEntry.SOURCE_BACKEND,) * 3 + (AuditEntry.SOURCE_SIGNAL,):
        write_row(source)


def count(page: Page, label: str) -> Locator:
    return page.locator(TOTALS).locator("article").filter(has_text=label)


def page_loads(probe: PageProbe, since: int) -> list[str]:
    return [
        response.url
        for response in probe.responses[since:]
        if response.request.resource_type == "document"
        or "x-next-navigate" in response.request.headers
    ]


def boundary_loads(probe: PageProbe, since: int) -> list[str]:
    return [
        response.url
        for response in probe.responses[since:]
        if "x-next-boundary" in response.request.headers
    ]


def test_back_fetches_the_totals_again_over_the_restored_page(
    page: Page, base_url: str, split_log: None, next_probe: PageProbe
) -> None:
    page.goto(f"{base_url}/admin/audit/")
    wait_for_runtime(page)
    mark_document(page)
    page.locator(ZONE).scroll_into_view_if_needed()
    expect(count(page, "Backend rows").get_by_text("3", exact=True)).to_be_visible()

    page.get_by_role("link", name="Home", exact=True).click()
    expect(page).to_have_url(f"{base_url}/")
    expect(page.locator(ZONE)).to_have_count(0)
    write_row(AuditEntry.SOURCE_BACKEND)
    since = request_baseline(page, next_probe)

    page.go_back()

    expect(page).to_have_url(f"{base_url}/admin/audit/")
    expect(count(page, "Backend rows").get_by_text("4", exact=True)).to_be_visible()
    expect(count(page, "Signal rows").get_by_text("1", exact=True)).to_be_visible()
    assert_same_document(page)
    assert page_loads(next_probe, since.answered) == []
    assert boundary_loads(next_probe, since.answered) == [f"{base_url}/admin/audit/"]
