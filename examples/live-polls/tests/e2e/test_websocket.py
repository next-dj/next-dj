import json
import re
from contextlib import ExitStack

import pytest
from e2e_support.browser import (
    PageProbe,
    expect_no_partial_request,
    request_baseline,
    wait_for_runtime,
)
from e2e_support.server import DrainedServers, serve_realtime
from playwright.sync_api import Page, Request, WebSocket, WebSocketRoute, expect
from polls.models import Poll

from next.partial import Patches
from next.realtime import publish


pytestmark = [pytest.mark.e2e, pytest.mark.django_db(transaction=True)]

ANNOUNCEMENT = "[data-poll-vote-announcement]"
RECORD_GAPS = """() => {
    window.gaps = [];
    window.Next.on("next:stream-gap", (gap) => window.gaps.push(gap));
}"""
COUNT_GAPS = "() => window.gaps.length"
RECORD_STATES = """() => {
    window.states = [];
    window.Next.on("next:stream-state", (detail) =>
        window.states.push(`${detail.state} ${detail.transport}`));
}"""
RETURNED = "() => window.states.at(-1) === 'open ws'"
RETURN_MS = 30_000
REFUSED = "ERR_CONNECTION_REFUSED"


def test_authorized_poll_updates_a_second_tab_over_websocket(
    page: Page, asgi_server: str, tabs_or_spaces: Poll
) -> None:
    tabs = tabs_or_spaces.choices.get(text="Tabs")
    watcher = page.context.new_page()
    frames: list[str | bytes] = []
    sockets: list[str] = []

    def record_frame(payload: str | bytes) -> None:
        frames.append(payload)

    def record_frames(websocket: WebSocket) -> None:
        if websocket.url.endswith("/_next/ws/"):
            sockets.append(websocket.url)
            websocket.on("framereceived", record_frame)

    page.on("websocket", record_frames)
    watcher.on("websocket", record_frames)
    page.goto(f"{asgi_server}/polls/{tabs_or_spaces.pk}/")
    watcher.goto(f"{asgi_server}/polls/{tabs_or_spaces.pk}/")
    wait_for_runtime(page)
    wait_for_runtime(watcher)
    expect(page.locator("[data-poll-chart-votes]").first).to_have_text("0")
    expect(watcher.locator("[data-poll-chart-votes]").first).to_have_text("0")
    page.get_by_role("button", name="Tabs", exact=True).click()
    expect(watcher.locator("[data-poll-chart-votes]").first).to_have_text("1")
    expect(page.locator("[data-poll-chart-votes]").first).to_have_text("1")
    watcher.close()
    page.close()
    messages = [json.loads(frame) for frame in frames if isinstance(frame, str)]
    assert len(sockets) == 2
    assert any(
        message.get("type") == "patches" and isinstance(message.get("data"), dict)
        for message in messages
    )
    tabs.refresh_from_db()
    assert tabs.votes == 1


def test_a_socket_from_a_foreign_origin_is_refused(
    page: Page, next_probe: PageProbe, asgi_server: str, tabs_or_spaces: Poll
) -> None:
    port = asgi_server.rsplit(":", 1)[1]
    page.goto(f"http://localhost:{port}/polls/{tabs_or_spaces.pk}/")
    opened = page.evaluate(
        """url => new Promise(resolve => {
            const socket = new WebSocket(url);
            socket.onopen = () => resolve(true);
            socket.onclose = () => resolve(false);
        })""",
        f"ws://127.0.0.1:{port}/_next/ws/",
    )
    assert opened is False
    assert any("403" in entry for entry in next_probe.console)
    next_probe.console.clear()


def announce_votes(poll: Poll, total_votes: int) -> None:
    publish(
        f"poll:{poll.pk}",
        Patches(None).event("poll:votes", {"total_votes": total_votes}),
        on_commit=False,
    )


def is_hello(payload: str | bytes) -> bool:
    return isinstance(payload, str) and json.loads(payload).get("type") == "hello"


def test_a_dropped_socket_replays_the_missed_votes_without_a_resync_get(
    page: Page, next_probe: PageProbe, asgi_server: str, tabs_or_spaces: Poll
) -> None:
    sockets: list[WebSocketRoute] = []

    def proxy(route: WebSocketRoute) -> None:
        first = not sockets
        sockets.append(route)
        if not first:
            announce_votes(tabs_or_spaces, 2)
            announce_votes(tabs_or_spaces, 3)
        server = route.connect_to_server()

        def relay(message: str | bytes) -> None:
            route.send(message)
            if first and is_hello(message):
                announce_votes(tabs_or_spaces, 1)

        server.on_message(relay)

    page.route_web_socket(re.compile(r"/_next/ws/$"), proxy)
    page.goto(f"{asgi_server}/polls/{tabs_or_spaces.pk}/")
    wait_for_runtime(page)
    page.evaluate(RECORD_GAPS)
    expect(page.locator(ANNOUNCEMENT)).to_have_text("1 total votes")
    baseline = request_baseline(page, next_probe)
    gaps = page.evaluate(COUNT_GAPS)

    with page.expect_websocket(lambda websocket: websocket.url.endswith("/_next/ws/")):
        sockets[0].close(code=4000)

    expect(page.locator(ANNOUNCEMENT)).to_have_text("3 total votes")
    expect_no_partial_request(page, next_probe, baseline)
    assert page.evaluate(COUNT_GAPS) == gaps


def test_a_tab_returns_over_the_websocket_after_the_server_was_away(
    page: Page,
    next_probe: PageProbe,
    drained_servers: DrainedServers,
    tabs_or_spaces: Poll,
) -> None:
    refused: list[str] = []

    def refused_twice(request: Request) -> bool:
        if request.url.endswith("/stream/"):
            refused.append(request.url)
        return len(refused) == 2

    with ExitStack() as running:
        first = running.enter_context(serve_realtime())
        page.goto(f"{first.url}/polls/{tabs_or_spaces.pk}/")
        wait_for_runtime(page)
        expect(page.locator("[data-poll-watchers]")).to_have_text("1 watching")
        announce_votes(tabs_or_spaces, 1)
        expect(page.locator(ANNOUNCEMENT)).to_have_text("1 total votes")
        page.evaluate(RECORD_STATES)
        with page.expect_event("requestfailed", refused_twice, timeout=RETURN_MS):
            running.close()

    announce_votes(tabs_or_spaces, 2)

    with drained_servers.realtime(port=first.config.port):
        page.wait_for_function(RETURNED, timeout=RETURN_MS)
        expect(page.locator(ANNOUNCEMENT)).to_have_text("2 total votes")

    states = page.evaluate("() => window.states")
    assert states == ["connecting ws", "open ws"]
    next_probe.console[:] = [line for line in next_probe.console if REFUSED not in line]
    next_probe.failed_requests[:] = [
        line for line in next_probe.failed_requests if REFUSED not in line
    ]
