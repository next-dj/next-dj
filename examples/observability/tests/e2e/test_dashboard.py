import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.cache import cache
from e2e_support.browser import (
    PageProbe,
    applied_count,
    expect_no_partial_request,
    request_baseline,
    stop_clock,
    wait_for_apply,
    wait_for_runtime,
)
from obs import metrics
from obs.metrics import PREFIX
from playwright.sync_api import Locator, Page, Response, expect


pytestmark = pytest.mark.e2e

FrozenNow = Callable[[datetime], AbstractContextManager[object]]

CDN_HOSTS = frozenset({"unpkg.com", "cdn.jsdelivr.net"})

SPARKLINE = "#sparkline-mount"
SPARK_BARS = f"{SPARKLINE} li"
TOTALS_ZONE = "overview-totals"
WINDOW_ZONE = "stats-window"
CANVAS = "#render-chart-canvas"
PULSE_TARGET = "[data-metric-pulse-target]"
SEEDED_MINUTES_BACK = 30
SEEDED_RENDERS = 500
CULLED_PAGE = "obs/pages/stats/page.py"
DIGEST = re.compile(r"Reference [0-9a-f]{12}")

READ_CHART = (
    "() => { const chart = window.Chart.getChart('render-chart-canvas');"
    " return chart === undefined ? null :"
    " { labels: chart.data.labels, values: chart.data.datasets[0].data }; }"
)


def is_totals_poll(response: Response) -> bool:
    return TOTALS_ZONE in response.request.headers.get("x-next-zone", "")


def zone(page: Page, name: str) -> Locator:
    return page.locator(f"[data-next-zone='{name}']")


def busiest_widget(page: Page) -> Locator:
    section = page.locator("section").filter(
        has=page.get_by_role("heading", name="Busiest pages", exact=True)
    )
    return section.locator("[data-next-boundary]")


def stat(page: Page, label: str) -> Locator:
    return page.locator("article").filter(has_text=label).locator("p").nth(1)


def stat_number(page: Page, label: str) -> int:
    return int(stat(page, label).inner_text())


def polled_totals(page: Page) -> Locator:
    return page.locator(f"[data-next-zone='{TOTALS_ZONE}'][data-next-poll]")


def refresh_option(page: Page, label: str) -> Locator:
    picker = page.get_by_role("group", name="Auto-refresh")
    return picker.get_by_role("button", name=label, exact=True)


def choose_refresh(page: Page, label: str) -> None:
    seen = applied_count(page)
    refresh_option(page, label).click()
    wait_for_apply(page, seen)
    expect(refresh_option(page, label)).to_have_attribute("aria-pressed", "true")


def test_the_overview_boots_and_babel_draws_the_react_sparkline(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)

    expect(page.locator(SPARK_BARS)).to_have_count(5)
    expect(page.locator(SPARKLINE)).to_contain_text("pages_rendered")
    cdn = [
        response
        for response in next_probe.responses
        if urlsplit(response.url).hostname in CDN_HOSTS
    ]
    assert len(cdn) == 3
    assert {response.status for response in cdn} == {200}


def test_the_busiest_pages_widget_swaps_its_loading_ui_on_load(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(base_url)
    wait_for_runtime(page)
    busiest = busiest_widget(page)
    expect(busiest.locator("li")).not_to_have_count(0)
    expect(busiest.get_by_text("Loading the busiest pages")).to_have_count(0)
    expect(busiest).to_contain_text("obs/pages/page.py")
    expect(busiest).to_have_attribute("data-next-state", "ready")
    fetched = next_probe.partial_requests(zone=busiest.get_attribute("id"))
    assert [response.request.method for response in fetched] == ["GET"]


def test_a_culled_render_count_takes_down_the_latency_widget_alone(
    page: Page, base_url: str
) -> None:
    metrics.incr("pages.rendered", CULLED_PAGE)
    metrics.incr("pages.duration_ms_total", CULLED_PAGE, by=40)
    cache.delete(f"{PREFIX}pages.rendered:{CULLED_PAGE}")

    page.goto(base_url)
    wait_for_runtime(page)

    latency = page.locator("section").filter(
        has=page.get_by_role("heading", name="Render latency", exact=True)
    )
    alert = latency.get_by_role("alert")
    expect(alert).to_contain_text("Render latency is unavailable")
    expect(alert).to_contain_text(DIGEST)
    expect(latency.locator("[data-next-state='error']")).to_have_attribute(
        "data-next-error", "error"
    )
    expect(latency.locator("table")).to_have_count(0)
    expect(page.locator(SPARK_BARS)).to_have_count(5)
    expect(busiest_widget(page)).to_contain_text("obs/pages/page.py")
    expect(stat(page, "Pages rendered")).to_have_text(re.compile(r"^\d+$"))


def test_the_polling_zone_refreshes_its_counters_on_its_own(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.clock.install()
    page.goto(base_url)
    wait_for_runtime(page)
    expect(busiest_widget(page)).to_have_attribute("data-next-state", "ready")
    stop_clock(page)
    before = stat_number(page, "Pages rendered")

    for _ in range(3):
        seen = applied_count(page)
        with page.expect_response(is_totals_poll):
            page.clock.run_for(5_000)
        wait_for_apply(page, seen)

    expect(stat(page, "Pages rendered")).not_to_have_text(str(before))
    polls = next_probe.partial_requests(zone=TOTALS_ZONE)
    assert [response.request.method for response in polls] == ["GET"] * 3
    assert stat_number(page, "Pages rendered") > before


def test_the_auto_refresh_picker_stops_and_restarts_the_totals_poll(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.clock.install()
    page.goto(base_url)
    wait_for_runtime(page)
    expect(busiest_widget(page)).to_have_attribute("data-next-state", "ready")
    expect(refresh_option(page, "5s")).to_have_attribute("aria-pressed", "true")
    expect(polled_totals(page)).to_have_attribute("data-next-poll", "5000")

    choose_refresh(page, "Off")
    expect(page).to_have_url(f"{base_url}/?refresh=off")
    expect(refresh_option(page, "5s")).to_have_attribute("aria-pressed", "false")
    expect(polled_totals(page)).to_have_count(0)
    seen = request_baseline(page, next_probe)
    page.clock.run_for(15_000)
    expect_no_partial_request(page, next_probe, seen)

    choose_refresh(page, "5s")
    expect(page).to_have_url(f"{base_url}/?refresh=5s")
    expect(polled_totals(page)).to_have_attribute("data-next-poll", "5000")
    stop_clock(page)
    since = len(next_probe.responses)
    with page.expect_response(is_totals_poll) as tick:
        page.clock.run_for(5_000)
    assert parse_qs(urlsplit(tick.value.url).query) == {"refresh": ["5s"]}
    polls = next_probe.partial_requests(zone=TOTALS_ZONE, since=since)
    assert [response.request.method for response in polls] == ["GET"]


def test_the_stats_page_hands_chart_js_the_windowed_totals(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    page.goto(f"{base_url}/stats/")
    wait_for_runtime(page)

    expect(page.locator(CANVAS)).to_be_visible()
    chart = page.evaluate(READ_CHART)
    assert chart is not None
    assert chart["labels"] == ["pages", "components", "actions"]
    assert chart["values"][1] > 0


def test_switching_the_window_reaggregates_the_totals_and_pulses_them(
    page: Page, base_url: str, frozen_now: FrozenNow
) -> None:
    with frozen_now(datetime.now(tz=UTC) - timedelta(minutes=SEEDED_MINUTES_BACK)):
        metrics.incr("pages.rendered", "long/ago/page.py", by=SEEDED_RENDERS)

    page.goto(f"{base_url}/stats/")
    wait_for_runtime(page)
    expect(zone(page, WINDOW_ZONE)).to_have_text("Window: 5m")
    narrow = stat_number(page, "Pages")
    assert narrow < SEEDED_RENDERS

    seen = applied_count(page)
    page.select_option("select[name='window']", "1h")
    page.get_by_role("button", name="Apply").click()
    wait_for_apply(page, seen)

    expect(zone(page, WINDOW_ZONE)).to_have_text("Window: 1h")
    expect(page.locator(PULSE_TARGET)).to_have_attribute("data-pulse-window", "1h")
    expect(page).to_have_url(f"{base_url}/stats/?window=1h")
    assert stat_number(page, "Pages") >= narrow + SEEDED_RENDERS

    page.go_back()
    expect(page).to_have_url(f"{base_url}/stats/")
    expect(zone(page, WINDOW_ZONE)).to_have_text("Window: 5m")


def test_a_stats_subpage_ships_neither_the_pulse_handler_nor_its_zone(
    page: Page, base_url: str, next_probe: PageProbe
) -> None:
    page.goto(base_url)
    page.goto(f"{base_url}/stats/pages/")
    wait_for_runtime(page)

    expect(page.get_by_role("heading", name="Per-page render counts")).to_be_visible()
    expect(page.locator("tbody tr")).not_to_have_count(0)
    expect(zone(page, WINDOW_ZONE)).to_have_text("Window: 5m")
    expect(page.locator(PULSE_TARGET)).to_have_count(0)
    assert [
        response.url for response in next_probe.responses if "stats.js" in response.url
    ] == []
    assert [
        response
        for response in next_probe.partial_requests()
        if response.url.startswith(f"{base_url}/stats/")
    ] == []


def test_the_window_filter_on_a_subpage_carries_it_to_the_live_page(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    page.goto(f"{base_url}/stats/pages/")
    wait_for_runtime(page)

    page.select_option("select[name='window']", "1h")
    page.get_by_role("button", name="Apply").click()

    expect(page).to_have_url(f"{base_url}/stats/?window=1h")
    expect(zone(page, WINDOW_ZONE)).to_have_text("Window: 1h")
    expect(page.locator(PULSE_TARGET)).to_have_count(1)
    assert page.locator(PULSE_TARGET).get_attribute("data-pulse-window") is None
