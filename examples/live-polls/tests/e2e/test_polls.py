import re
from collections.abc import Iterator
from datetime import timedelta

import pytest
from django.utils import timezone
from e2e_support.browser import (
    CDN_URL_PATTERN,
    PageProbe,
    applied_count,
    assert_same_document,
    bridge_events,
    expect_no_partial_request,
    mark_document,
    wait_for_apply,
    wait_for_presence,
    wait_for_runtime,
)
from e2e_support.settings import CONTEXT_ARGS
from playwright.sync_api import Browser, Locator, Page, Response, Route, expect
from polls.models import Choice, Poll
from polls.realtime import publish_phase

from next.partial import Patches
from next.realtime import publish


pytestmark = pytest.mark.e2e

CHART_APP = "[data-poll-chart-app]"
VUE_ROW = f"{CHART_APP} li[data-just-updated]"
TOTAL = "[data-poll-chart-total]"
DIALOG = "dialog[data-next-dialog]"
MODAL = "dialog[data-next-dialog]:modal"

TAG_VUE_APP = f"() => {{ document.querySelector('{CHART_APP}').__vue_app__.kept = 1; }}"
READ_VUE_APP = f"() => document.querySelector('{CHART_APP}').__vue_app__?.kept ?? null"


@pytest.fixture()
def vim_or_emacs(demo_data: None) -> Poll:
    return Poll.objects.get(question="Vim or Emacs?")


@pytest.fixture()
def watcher(page: Page, tabs_or_spaces: Poll) -> Iterator[Page]:
    """Return a second tab watching the poll, released by a publish on teardown."""
    second = page.context.new_page()
    bridge_events(second)
    probe = PageProbe()
    probe.attach(second)
    yield second
    probe.detach(second)
    second.close()
    publish(
        f"poll:{tabs_or_spaces.pk}",
        Patches(None).refresh(zone="poll-results"),
        on_commit=False,
    )
    assert probe.problems() == []


@pytest.fixture()
def no_script_page(browser: Browser) -> Iterator[Page]:
    """Return a page with scripting off, the path the vote form must still serve."""
    context = browser.new_context(**CONTEXT_ARGS, java_script_enabled=False)

    def blank(route: Route) -> None:
        route.fulfill(status=200, content_type="text/css", body="")

    context.route(CDN_URL_PATTERN, blank)
    yield context.new_page()
    context.close()


def open_poll(page: Page, base_url: str, poll: Poll, suffix: str = "") -> None:
    page.goto(f"{base_url}/polls/{poll.pk}/{suffix}")
    wait_for_runtime(page)
    wait_for_presence(page)
    expect(page.locator(VUE_ROW)).to_have_count(poll.choices.count())


def votes_of(page: Page, choice: Choice) -> Locator:
    return page.locator(
        f"{CHART_APP} li[data-choice-id='{choice.pk}'] [data-poll-chart-votes]"
    )


def row_of(page: Page, choice: Choice) -> Locator:
    return page.locator(f"{CHART_APP} li[data-choice-id='{choice.pk}']")


def bar_of(page: Page, choice: Choice) -> Locator:
    return page.locator(f"{CHART_APP} li[data-choice-id='{choice.pk}'] .poll-chart-bar")


def vote_for(page: Page, choice: Choice) -> None:
    seen = applied_count(page)
    with page.expect_response(lambda response: response.request.method == "POST"):
        page.get_by_role("button", name=choice.text, exact=True).click()
    wait_for_apply(page, seen)


def vote_posts(probe: PageProbe) -> list[Response]:
    return [
        response
        for response in probe.partial_requests()
        if response.request.method == "POST"
    ]


def test_the_vue_island_mounts_and_draws_the_bars_the_server_never_sizes(
    page: Page, base_url: str, tabs_or_spaces: Poll, next_probe: PageProbe
) -> None:
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    spaces = tabs_or_spaces.choices.get(text="Spaces")
    Choice.objects.filter(pk=tabs.pk).update(votes=3)
    Choice.objects.filter(pk=spaces.pk).update(votes=1)

    open_poll(page, base_url, tabs_or_spaces)

    bundles = [
        response
        for response in next_probe.responses
        if "/static/polls/dist/assets/" in response.url
    ]
    assert bundles
    assert {response.status for response in bundles} == {200}
    expect(votes_of(page, tabs)).to_have_text("3")
    expect(page.locator(TOTAL)).to_have_text("4")
    assert bar_of(page, tabs).evaluate("element => element.style.width") == "75%"
    assert bar_of(page, spaces).evaluate("element => element.style.width") == "25%"
    expect_no_partial_request(page, next_probe)


def test_poll_deadline_uses_the_stream_clock_and_disables_votes(
    page: Page, base_url: str, tabs_or_spaces: Poll, next_probe: PageProbe
) -> None:
    tabs_or_spaces.closes_at = timezone.now() + timedelta(hours=1)
    tabs_or_spaces.save(update_fields=("closes_at",))
    page.clock.install()

    open_poll(page, base_url, tabs_or_spaces)

    status = page.locator("[data-poll-status]")
    countdown = page.locator("[data-poll-countdown]")
    expect(countdown).to_have_text(re.compile(r"^Voting closes in \d+ seconds$"))
    remaining = int(re.findall(r"\d+", countdown.inner_text())[0])
    assert 60 < remaining <= 3600
    expect(status).to_have_text("Voting is open")
    expect(page.get_by_role("button", name="Tabs", exact=True)).to_be_enabled()

    tabs_or_spaces.closes_at = timezone.now() + timedelta(seconds=30)
    tabs_or_spaces.save(update_fields=("closes_at",))
    publish_phase(tabs_or_spaces, on_commit=False)

    deadline = str(int(tabs_or_spaces.closes_at.timestamp() * 1000))
    expect(page.locator("[data-poll-chart]")).to_have_attribute(
        "data-poll-deadline", deadline
    )
    expect(status).to_have_text("Voting is open")
    page.clock.fast_forward("00:45")

    expect(status).to_have_text("Voting is closed")
    expect(countdown).to_have_text("")
    expect(page.get_by_role("button", name="Tabs", exact=True)).to_be_disabled()
    expect_no_partial_request(page, next_probe)


def test_voting_repaints_the_zone_through_the_very_same_vue_instance(
    page: Page, base_url: str, tabs_or_spaces: Poll, next_probe: PageProbe
) -> None:
    open_poll(page, base_url, tabs_or_spaces)
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    mark_document(page)
    page.evaluate(TAG_VUE_APP)

    vote_for(page, tabs)

    expect(votes_of(page, tabs)).to_have_text("1")
    expect(page.locator(TOTAL)).to_have_text("1")
    expect(page.locator(VUE_ROW)).to_have_count(tabs_or_spaces.choices.count())
    expect(row_of(page, tabs)).to_have_attribute("data-just-updated", "true")
    assert bar_of(page, tabs).evaluate("element => element.style.width") == "100%"
    assert page.evaluate(READ_VUE_APP) == 1
    assert_same_document(page)
    assert [response.status for response in vote_posts(next_probe)] == [200]
    tabs.refresh_from_db()
    assert tabs.votes == 1


def test_a_vote_in_one_tab_reaches_a_second_tab_over_the_event_stream(
    page: Page, base_url: str, watcher: Page, tabs_or_spaces: Poll
) -> None:
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    spaces = tabs_or_spaces.choices.get(text="Spaces")
    open_poll(page, base_url, tabs_or_spaces)
    open_poll(watcher, base_url, tabs_or_spaces)
    expect(votes_of(watcher, tabs)).to_have_text("0")

    vote_for(page, tabs)

    expect(votes_of(watcher, tabs)).to_have_text("1")
    expect(watcher.locator(TOTAL)).to_have_text("1")
    expect(row_of(watcher, tabs)).to_have_attribute("data-just-updated", "true")
    expect(row_of(watcher, spaces)).to_have_attribute("data-just-updated", "false")
    expect(votes_of(page, tabs)).to_have_text("1")


def test_the_voting_tab_drops_the_echo_of_its_own_change(
    page: Page,
    base_url: str,
    watcher: Page,
    tabs_or_spaces: Poll,
    next_probe: PageProbe,
) -> None:
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    open_poll(page, base_url, tabs_or_spaces)
    open_poll(watcher, base_url, tabs_or_spaces)

    vote_for(page, tabs)

    expect(votes_of(watcher, tabs)).to_have_text("1")
    expect(votes_of(page, tabs)).to_have_text("1")
    expect(page.locator(TOTAL)).to_have_text("1")
    methods = [response.request.method for response in next_probe.partial_requests()]
    assert methods == ["POST"]


def test_a_choice_that_drifted_to_another_poll_is_refused_with_a_toast(
    page: Page,
    base_url: str,
    tabs_or_spaces: Poll,
    vim_or_emacs: Poll,
    next_probe: PageProbe,
) -> None:
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    spaces = tabs_or_spaces.choices.get(text="Spaces")
    open_poll(page, base_url, tabs_or_spaces)
    page.evaluate(TAG_VUE_APP)
    Choice.objects.filter(pk=spaces.pk).update(poll=vim_or_emacs)

    vote_for(page, spaces)

    assert [response.status for response in vote_posts(next_probe)] == [200]
    expect(page.locator("[data-next-toast='error']")).to_contain_text(
        "Select a valid choice."
    )
    expect(page.get_by_role("button", name="Spaces", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Tabs", exact=True)).to_have_count(1)
    expect(votes_of(page, tabs)).to_have_text("0")
    expect(page.locator(TOTAL)).to_have_text("0")
    assert page.evaluate(READ_VUE_APP) == 1
    tabs.refresh_from_db()
    spaces.refresh_from_db()
    assert (tabs.votes, spaces.votes) == (0, 0)


def test_without_scripting_the_server_still_counts_the_vote(
    no_script_page: Page, base_url: str, tabs_or_spaces: Poll
) -> None:
    page = no_script_page
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    page.goto(f"{base_url}/polls/{tabs_or_spaces.pk}/")

    expect(page.locator(VUE_ROW)).to_have_count(0)
    expect(votes_of(page, tabs)).to_have_text("0")

    page.get_by_role("button", name="Tabs", exact=True).click()

    expect(page).to_have_url(f"{base_url}/polls/{tabs_or_spaces.pk}/")
    expect(votes_of(page, tabs)).to_have_text("1")
    expect(page.locator(TOTAL)).to_have_text("1")
    assert bar_of(page, tabs).evaluate("element => element.style.width") == "0%"
    tabs.refresh_from_db()
    assert tabs.votes == 1


def test_the_embed_widget_draws_its_own_document_shell(
    page: Page, base_url: str, tabs_or_spaces: Poll
) -> None:
    open_poll(page, base_url, tabs_or_spaces, "embed/")

    expect(page).to_have_title("Tabs or spaces? (embed) · next.dj polls")
    expect(page.get_by_role("heading", name="Tabs or spaces?")).to_have_count(1)
    expect(page.get_by_text("next.dj Live polls")).to_have_count(0)
    expect(page.get_by_text("All polls")).to_have_count(0)
    expect(page.get_by_text("open polls")).to_have_count(0)
    expect(page.get_by_role("link", name="Open the full poll")).to_have_attribute(
        "href", f"/polls/{tabs_or_spaces.pk}/"
    )


def test_a_vote_on_the_poll_page_reaches_the_embed_widget_live(
    page: Page, base_url: str, watcher: Page, tabs_or_spaces: Poll
) -> None:
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    open_poll(page, base_url, tabs_or_spaces)
    open_poll(watcher, base_url, tabs_or_spaces, "embed/")
    expect(votes_of(watcher, tabs)).to_have_text("0")

    vote_for(page, tabs)

    expect(votes_of(watcher, tabs)).to_have_text("1")
    expect(watcher.locator(TOTAL)).to_have_text("1")
    expect(row_of(watcher, tabs)).to_have_attribute("data-just-updated", "true")


def test_voting_inside_the_embed_widget_repaints_its_zone(
    page: Page, base_url: str, tabs_or_spaces: Poll
) -> None:
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    open_poll(page, base_url, tabs_or_spaces, "embed/")
    mark_document(page)

    vote_for(page, tabs)

    expect(votes_of(page, tabs)).to_have_text("1")
    expect(page.locator(TOTAL)).to_have_text("1")
    assert_same_document(page)


def test_the_poll_page_links_to_its_embed_widget(
    page: Page, base_url: str, tabs_or_spaces: Poll
) -> None:
    open_poll(page, base_url, tabs_or_spaces)

    page.get_by_role("link", name="Embed").click()
    page.get_by_role("link", name="Preview the widget").click()

    expect(page).to_have_url(f"{base_url}/polls/{tabs_or_spaces.pk}/embed/")
    expect(page.get_by_text("next.dj Live polls")).to_have_count(0)


def test_the_embed_snippet_opens_over_the_poll_address_and_back_leaves_the_poll(
    page: Page, base_url: str, tabs_or_spaces: Poll
) -> None:
    page.goto(f"{base_url}/polls/")
    wait_for_runtime(page)
    mark_document(page)
    page.get_by_role("link", name=tabs_or_spaces.question).click()
    detail_url = f"{base_url}/polls/{tabs_or_spaces.pk}/"
    expect(page.locator(VUE_ROW)).to_have_count(tabs_or_spaces.choices.count())

    page.get_by_role("link", name="Embed").click()

    dialog = page.locator(DIALOG)
    expect(dialog).to_have_count(1)
    expect(page.locator(MODAL)).to_have_count(1)
    expect(dialog.get_by_label("Embed snippet")).to_contain_text(
        f"/polls/{tabs_or_spaces.pk}/embed/"
    )
    expect(page).to_have_title("Embed · Tabs or spaces? · next.dj polls")
    assert page.url == detail_url

    page.go_back()

    expect(page).to_have_url(f"{base_url}/polls/")
    expect(page.locator(DIALOG)).to_have_count(0)
    assert_same_document(page)


def test_escape_closes_the_embed_snippet(
    page: Page, base_url: str, tabs_or_spaces: Poll
) -> None:
    open_poll(page, base_url, tabs_or_spaces)
    page.get_by_role("link", name="Embed").click()
    expect(page.locator(MODAL)).to_have_count(1)

    page.keyboard.press("Escape")

    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page).to_have_title("Tabs or spaces? · next.dj polls")
    assert page.url == f"{base_url}/polls/{tabs_or_spaces.pk}/"
