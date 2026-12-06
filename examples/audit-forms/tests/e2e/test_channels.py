import threading

import pytest
from access.models import AuditEntry, AuditEntryQuerySet
from e2e_support.browser import (
    PageProbe,
    assert_same_document,
    expect_no_partial_request,
    mark_document,
    request_baseline,
    wait_for_runtime,
)
from playwright.sync_api import Page, Route, expect


pytestmark = pytest.mark.e2e

BALANCE = "[data-channel-balance]"
SKELETON = "[data-channel-skeleton]"
INJECTED = "[data-injected]"
BACKEND_METER = "[data-channel-meter='backend']"
SIGNAL_METER = "[data-channel-meter='signal']"
READ_TIMEOUT_SECONDS = 10
REFETCH_TIMEOUT_MS = 8_000

VIOLATIONS = """
window.__violations = [];
document.addEventListener("securitypolicyviolation", (event) => {
  window.__violations.push(event.violatedDirective);
});
"""


@pytest.fixture()
def split_log() -> None:
    for source in (AuditEntry.SOURCE_BACKEND,) * 3 + (AuditEntry.SOURCE_SIGNAL,):
        AuditEntry.objects.create(
            action_name="access_request_wizard",
            kind=AuditEntry.KIND_DISPATCHED,
            source=source,
            response_status=302,
        )


@pytest.fixture()
def slow_read(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    released = threading.Event()
    of_kind = AuditEntryQuerySet.of_kind

    def slow(self: AuditEntryQuerySet, kind: str) -> AuditEntryQuerySet:
        released.wait(READ_TIMEOUT_SECONDS)
        return of_kind(self, kind)

    monkeypatch.setattr(AuditEntryQuerySet, "of_kind", slow)
    return released


def inject_style(route: Route) -> None:
    response = route.fetch()
    body = response.text().replace(
        '<div class="space-y-6">',
        '<div class="space-y-6" data-injected style="outline: 4px solid red">',
        1,
    )
    route.fulfill(response=response, body=body)


def outline(page: Page) -> str:
    return page.locator(INJECTED).evaluate("(el) => getComputedStyle(el).outlineStyle")


def take_refusals(probe: PageProbe) -> int:
    refused = [entry for entry in probe.console if "inline style" in entry]
    probe.console[:] = [entry for entry in probe.console if entry not in refused]
    return len(refused)


def open_channels(page: Page, base_url: str) -> None:
    page.add_init_script(VIOLATIONS)
    page.goto(f"{base_url}/admin/channels/")
    wait_for_runtime(page)
    mark_document(page)


def leave_for_home(page: Page, base_url: str) -> None:
    page.get_by_role("link", name="Home", exact=True).click()
    expect(page).to_have_url(f"{base_url}/")
    expect(
        page.locator("[data-channel-balance], [data-channel-skeleton]")
    ).to_have_count(0)


def violations(page: Page) -> list[str]:
    return page.evaluate("() => window.__violations")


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


def leave_while_loading(
    page: Page, base_url: str, slow_read: threading.Event, probe: PageProbe
) -> int:
    open_channels(page, base_url)
    expect(page.locator(SKELETON)).to_be_visible()
    assert violations(page) == []
    leave_for_home(page, base_url)
    slow_read.set()
    since = len(probe.responses)
    page.go_back()
    expect(page).to_have_url(f"{base_url}/admin/channels/")
    return since


def test_a_block_left_while_loading_loads_again_on_back(
    page: Page,
    base_url: str,
    split_log: None,
    slow_read: threading.Event,
    next_probe: PageProbe,
) -> None:
    since = leave_while_loading(page, base_url, slow_read, next_probe)

    expect(page.locator(BALANCE)).to_be_visible(timeout=REFETCH_TIMEOUT_MS)
    expect(page.locator(SKELETON)).to_have_count(0)
    expect(page.locator(BALANCE)).to_contain_text("3 rows · 75%")
    expect(page.locator(BACKEND_METER)).to_have_attribute("style", "width: 75%;")
    assert_same_document(page)
    assert boundary_loads(next_probe, since) == [f"{base_url}/admin/channels/"]
    assert violations(page) == []


def test_back_restores_a_block_left_while_loading_from_the_snapshot(
    page: Page,
    base_url: str,
    split_log: None,
    slow_read: threading.Event,
    next_probe: PageProbe,
) -> None:
    since = leave_while_loading(page, base_url, slow_read, next_probe)

    expect(page.locator(BALANCE)).to_be_visible(timeout=REFETCH_TIMEOUT_MS)
    assert page_loads(next_probe, since) == []
    assert violations(page) == []


def test_a_style_the_script_set_survives_back_without_a_violation(
    page: Page, base_url: str, split_log: None, next_probe: PageProbe
) -> None:
    open_channels(page, base_url)
    expect(page.locator(BACKEND_METER)).to_have_attribute("style", "width: 75%;")
    expect(page.locator(SIGNAL_METER)).to_have_attribute("style", "width: 25%;")
    assert violations(page) == []

    leave_for_home(page, base_url)
    since = request_baseline(page, next_probe)

    page.go_back()

    expect(page).to_have_url(f"{base_url}/admin/channels/")
    expect(page.locator(BACKEND_METER)).to_have_attribute("style", "width: 75%;")
    expect(page.locator(SIGNAL_METER)).to_have_attribute("style", "width: 25%;")
    assert_same_document(page)
    expect_no_partial_request(page, next_probe, since)
    assert page_loads(next_probe, since.answered) == []
    assert violations(page) == []


def test_a_style_the_policy_refused_stays_refused_after_back(
    page: Page, base_url: str, split_log: None, next_probe: PageProbe
) -> None:
    page.route(f"{base_url}/admin/channels/", inject_style)
    open_channels(page, base_url)
    expect(page.locator(BACKEND_METER)).to_have_attribute("style", "width: 75%;")
    assert outline(page) == "none"
    assert violations(page) == ["style-src-attr"]

    leave_for_home(page, base_url)
    since = request_baseline(page, next_probe)

    page.go_back()

    expect(page).to_have_url(f"{base_url}/admin/channels/")
    expect(page.locator(BACKEND_METER)).to_have_attribute("style", "width: 75%;")
    assert outline(page) == "none"
    assert_same_document(page)
    expect_no_partial_request(page, next_probe, since)
    assert take_refusals(next_probe) == 1
