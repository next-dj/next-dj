import hashlib
import os
import pathlib
import re
import tempfile
import uuid
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from typing import NamedTuple

import pytest
from playwright.sync_api import (
    ConsoleMessage,
    Error,
    Locator,
    Page,
    Request,
    Response,
    Route,
)

from e2e_support.server import (
    DrainedServers,
    LiveAsgiServer,
    project_application,
    serve_asgi,
)
from e2e_support.suite import call_passed


CDN_URL_PATTERN = re.compile(
    r"^https://(?:cdn\.tailwindcss\.com|cdn\.jsdelivr\.net|unpkg\.com)(?:/|$)"
)

# Play CDN refetches ~400 KB per navigation, so bytes are cached once per machine.
CDN_CACHE_DIR = pathlib.Path(tempfile.gettempdir()) / "next-dj-e2e-cdn"

IGNORED_CONSOLE = (
    re.compile(r"cdn\.tailwindcss\.com should not be used in production"),
    re.compile(r"Third-party cookie will be blocked"),
    re.compile(r"You are using the in-browser Babel transformer"),
)

HTTP_ERROR_STATUS = 400

# A superseded GET is aborted on purpose by the latest-wins queue in wire.ts.
BENIGN_FAILURES = ("net::ERR_ABORTED",)

IGNORED_URLS = (re.compile(r"/favicon\.ico(?:\?|$)"), re.compile(r"\.map(?:\?|$)"))

# Neither event channel of the runtime carries every event, so the bridge takes both.
BUS_EVENTS = (
    "ready",
    "context-updated",
    "partial:before-request",
    "partial:before-apply",
    "partial:applied",
    "partial:error",
    "partial:layer-opened",
    "partial:layer-accepted",
    "partial:layer-dismissed",
    "next:toast",
    "next:presence",
)

DOM_EVENTS = (
    "next:mounted",
    "next:removed",
    "next:morph-element",
    "next:morph-attribute",
)

EVENT_BRIDGE = """
(() => {
  window.__nextEvents = [];
  const record = (name, channel, detail) => {
    window.__nextEvents.push({
      name,
      channel,
      kind: detail?.kind,
      url: detail?.url,
      zone: detail?.intent?.zone,
      at: Date.now(),
    });
  };
  for (const name of %(dom)s) {
    document.addEventListener(name, () => record(name, "dom"));
  }
  document.addEventListener(
    "load",
    (event) => {
      if (event.target instanceof HTMLScriptElement) {
        window.__nextEvents.push({
          name: "script:loaded",
          channel: "dom",
          src: event.target.src,
          at: Date.now(),
        });
      }
    },
    true,
  );
  const subscribe = () => {
    if (!window.Next || typeof window.Next.on !== "function") {
      setTimeout(subscribe, 0);
      return;
    }
    for (const name of %(bus)s) {
      window.Next.on(name, (detail) => record(name, "bus", detail));
    }
  };
  subscribe();
})();
"""

RUNTIME_READY = """
() => {
  if (typeof window.Next?.on !== "function") return false;
  let ready = false;
  const off = window.Next.on("ready", () => {
    ready = true;
  });
  off();
  const routed = window.Next.context.$router !== undefined;
  return ready && (!routed || window.Next.router !== undefined);
}
"""

# It sends nothing for the page on screen and settles once a prefetch may be sent.
PREFETCH_READY = "() => window.Next.router.prefetch(location.href)"

# Trusted input events of one task, so no pause between two keys outlasts a debounce.
TYPE_AT_ONCE = """
(field, text) => {
  field.focus();
  for (const key of text) document.execCommand("insertText", false, key);
}
"""

# The page clock runs on while the stop is on its way, and it never goes back.
CLOCK_LEAD_S = 1.0


def pytest_configure() -> None:
    """Let the suite reach the ORM from the thread playwright parks its loop in."""
    os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "1")


@dataclass
class PageProbe:
    """Collects browser-side noise so a test fails on it instead of ignoring it."""

    console: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    bad_responses: list[str] = field(default_factory=list)
    failed_requests: list[str] = field(default_factory=list)
    responses: list[Response] = field(default_factory=list)
    page: Page | None = None

    def on_console(self, message: ConsoleMessage) -> None:
        """Record an error or warning the page logged."""
        if message.type not in {"error", "warning"}:
            return
        if any(pattern.search(message.text) for pattern in IGNORED_CONSOLE):
            return
        location = message.location
        where = f"{location.get('url')}:{location.get('lineNumber')}"
        self.console.append(f"[{message.type}] {message.text} ({where})")

    def on_page_error(self, error: Error) -> None:
        """Record an uncaught exception, the loudest signal a page can give."""
        self.page_errors.append(f"{error.name}: {error.message}")

    def on_response(self, response: Response) -> None:
        """Keep every response and flag the failing ones."""
        self.responses.append(response)
        if response.status < HTTP_ERROR_STATUS:
            return
        if any(pattern.search(response.url) for pattern in IGNORED_URLS):
            return
        self.bad_responses.append(f"{response.status} {response.url}")

    def on_request_failed(self, request: Request) -> None:
        """Record a request the browser could not finish."""
        failure = request.failure or ""
        if any(benign in failure for benign in BENIGN_FAILURES):
            return
        if any(pattern.search(request.url) for pattern in IGNORED_URLS):
            return
        self.failed_requests.append(f"{failure} {request.url}")

    def attach(self, page: Page) -> None:
        """Subscribe to the four channels that carry browser problems."""
        self.page = page
        page.on("console", self.on_console)
        page.on("pageerror", self.on_page_error)
        page.on("response", self.on_response)
        page.on("requestfailed", self.on_request_failed)

    def detach(self, page: Page) -> None:
        """Unsubscribe so a teardown navigation cannot append late noise."""
        page.remove_listener("console", self.on_console)
        page.remove_listener("pageerror", self.on_page_error)
        page.remove_listener("response", self.on_response)
        page.remove_listener("requestfailed", self.on_request_failed)

    def flush(self) -> None:
        """Round-trip to the browser so late events land before the noise is read."""
        if self.page is None or self.page.is_closed():
            return
        with suppress(Error):
            self.page.evaluate("() => undefined")

    def problems(self) -> list[str]:
        """Return every recorded problem as a readable line."""
        return (
            [f"pageerror: {entry}" for entry in self.page_errors]
            + [f"console: {entry}" for entry in self.console]
            + [f"http: {entry}" for entry in self.bad_responses]
            + [f"netfail: {entry}" for entry in self.failed_requests]
        )

    def partial_requests(
        self, zone: str | None = None, *, since: int = 0
    ) -> list[Response]:
        """Return the partial responses other than prefetches, optionally one zone."""
        matched = []
        for response in self.responses[since:]:
            headers = response.request.headers
            if headers.get("x-next-request") != "1" or "x-next-prefetch" in headers:
                continue
            if zone is not None:
                targets = headers.get("x-next-zone", "").split(",")
                if zone not in [target.strip() for target in targets]:
                    continue
            matched.append(response)
        return matched


PROBE_KEY = pytest.StashKey[PageProbe]()


def _cache_path(url: str) -> pathlib.Path:
    digest = hashlib.sha256(url.encode()).hexdigest()[:16]
    suffix = ".css" if url.endswith(".css") else ".js"
    return CDN_CACHE_DIR / f"{digest}{suffix}"


def _content_type(path: pathlib.Path) -> str:
    return "text/css" if path.suffix == ".css" else "application/javascript"


def _serve_from_cache(route: Route) -> None:
    path = _cache_path(route.request.url)
    if not path.exists():
        fetched = route.fetch()
        if not fetched.ok:
            # Caching a failed fetch would replay the error page as a bundle forever.
            route.fulfill(response=fetched)
            return
        CDN_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        # Another xdist worker may write the same asset, so publish atomically.
        staging = path.with_suffix(f"{path.suffix}.{os.getpid()}.{uuid.uuid4().hex}")
        staging.write_bytes(fetched.body())
        staging.replace(path)
    route.fulfill(status=200, content_type=_content_type(path), body=path.read_bytes())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    """Fail the call phase on collected noise so failure artefacts are kept."""
    outcome = yield
    probe = item.stash.get(PROBE_KEY, None)
    if probe is None:
        return outcome
    probe.flush()
    problems = probe.problems()
    if problems:
        pytest.fail("the browser reported problems:\n  " + "\n  ".join(problems))
    return outcome


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Make every test that reaches the live server transactional, as its threads need.

    pytest-django reads the marker, a `transactional_db` asked at run time comes late.
    """
    for item in items:
        if "server" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.django_db(transaction=True))


@pytest.fixture(scope="session")
def server() -> Iterator[LiveAsgiServer]:
    """Serve the project under uvicorn for the whole session."""
    with serve_asgi(project_application()) as running:
        yield running


@pytest.fixture()
def drained_servers(
    request: pytest.FixtureRequest, server: LiveAsgiServer
) -> Iterator[DrainedServers]:
    """Drain the live servers after the browser contexts close, before the flush.

    A request the browser dropped then finishes its writes while the test holds the db.
    """
    request.getfixturevalue("transactional_db")
    with ExitStack() as stack:
        servers = DrainedServers(stack, server)
        yield servers
        servers.drain()


def bridge_events(page: Page) -> None:
    """Record the runtime events of every document the page loads from now on."""
    page.add_init_script(
        EVENT_BRIDGE % {"dom": list(DOM_EVENTS), "bus": list(BUS_EVENTS)}
    )


@pytest.fixture()
def next_probe(request: pytest.FixtureRequest) -> Iterator[PageProbe]:
    """Stub the CDN, bridge the runtime events, and collect browser noise.

    The page is set up after `drained_servers`, so its context closes before the drain.
    """
    request.getfixturevalue("drained_servers")
    page: Page = request.getfixturevalue("page")
    page.context.route(CDN_URL_PATTERN, _serve_from_cache)
    bridge_events(page)

    collected = PageProbe()
    collected.attach(page)
    request.node.stash[PROBE_KEY] = collected
    yield collected
    collected.detach(page)

    with suppress(Error):
        page.context.unroute_all(behavior="ignoreErrors")
    if call_passed(request.node):
        # A failed test keeps its page open for the failure screenshot.
        page.close()


@pytest.fixture(autouse=True)
def _next_browser_probe(request: pytest.FixtureRequest) -> None:
    """Drain every test that reaches the live server, probe each one that has a page."""
    if "server" in request.fixturenames:
        request.getfixturevalue("drained_servers")
    if "page" in request.fixturenames:
        request.getfixturevalue("next_probe")


def wait_for_runtime(page: Page, timeout: int = 10_000) -> None:
    """Block until the runtime has booted, and the router of a routed page with it."""
    page.wait_for_function(RUNTIME_READY, timeout=timeout)


def wait_for_prefetch(page: Page) -> None:
    """Block until a hover or a press of a link on a routed page is heard."""
    wait_for_runtime(page)
    page.evaluate(PREFETCH_READY)


def type_at_once(field: Locator, text: str) -> None:
    """Type `text` key by key with no pause a debounce could take for the end."""
    field.evaluate(TYPE_AT_ONCE, text)


def stop_clock(page: Page) -> None:
    """Stop the installed clock of the page, so only `run_for` moves its timers."""
    page.clock.pause_at(page.evaluate("() => Date.now() / 1000") + CLOCK_LEAD_S)


def mark_document(page: Page) -> None:
    """Tag the live document so `assert_same_document` can tell a reload apart."""
    page.evaluate("() => { window.__stillHere = true; }")


def assert_same_document(page: Page) -> None:
    """Fail when the page reloaded since `mark_document` tagged it."""
    if page.evaluate("() => window.__stillHere") is not True:
        pytest.fail("the page reloaded, the marked document is gone")


def history_entries(page: Page) -> list[str]:
    """Return the path and query of every history entry of the tab, oldest first."""
    return page.evaluate(
        "() => navigation.entries().map((entry) => new URL(entry.url))"
        ".map((url) => url.pathname + url.search)"
    )


def centre(element: Locator) -> tuple[float, float]:
    """Return where to click an element by mouse, as a locator waits out a page load."""
    element.scroll_into_view_if_needed()
    box = element.bounding_box()
    if box is None:
        pytest.fail("the element to click is not on screen")
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def applied_count(page: Page) -> int:
    """Return how many patch applications the bridge has recorded so far."""
    return page.evaluate(
        "() => (window.__nextEvents ?? [])"
        ".filter((entry) => entry.name === 'partial:applied').length"
    )


def wait_for_apply(page: Page, since: int, timeout: int = 10_000) -> None:
    """Block until one more patch lands than the caller already saw."""
    page.wait_for_function(
        "(seen) => (window.__nextEvents ?? [])"
        ".filter((entry) => entry.name === 'partial:applied').length > seen",
        arg=since,
        timeout=timeout,
    )


def wait_for_chunk(page: Page, name: str, timeout: int = 10_000) -> None:
    """Block until the runtime chunk of that name has run and installed its module."""
    page.wait_for_function(
        "(name) => (window.__nextEvents ?? []).some((entry) =>"
        " entry.name === 'script:loaded'"
        " && new URL(entry.src).pathname.endsWith(`/next.${name}.min.js`))",
        arg=name,
        timeout=timeout,
    )


def wait_for_presence(page: Page, timeout: int = 10_000) -> None:
    """Block until a presence snapshot arrived, which the server sends after hello."""
    page.wait_for_function(
        "() => (window.__nextEvents ?? [])"
        ".some((entry) => entry.name === 'next:presence')",
        timeout=timeout,
    )


@dataclass
class HeldRequests:
    """Requests a test keeps from the server until it releases them."""

    when: Callable[[Request], bool]
    routes: list[Route] = field(default_factory=list)
    released: bool = False

    def hold(self, route: Route) -> None:
        """Keep a matching request, and pass on any other or a late one."""
        if self.released or not self.when(route.request):
            route.fallback()
        else:
            self.routes.append(route)

    def release(self) -> None:
        """Send the kept requests, and every later one as it comes."""
        self.released = True
        for route in self.routes:
            route.fallback()


def hold_requests(
    page: Page,
    url: str | re.Pattern[str],
    when: Callable[[Request], bool] = lambda _request: True,
) -> HeldRequests:
    """Keep the requests to that URL which `when` picks from reaching the server."""
    held = HeldRequests(when)
    page.route(url, held.hold)
    return held


def _requested(page: Page) -> list[str]:
    """Return each zone and action request the bridge saw leave, by kind and URL."""
    return page.evaluate(
        "() => (window.__nextEvents ?? [])"
        ".filter((entry) => entry.name === 'partial:before-request'"
        " && ['zone', 'action'].includes(entry.kind))"
        ".map((entry) => `${entry.kind} ${entry.zone ?? '-'} ${entry.url}`)"
    )


class RequestBaseline(NamedTuple):
    """What an interaction is measured against, as counted before it ran."""

    sent: int = 0
    answered: int = 0


# The counts a page that has just loaded starts from.
PAGE_START = RequestBaseline()


def request_baseline(page: Page, probe: PageProbe) -> RequestBaseline:
    """Return the counts a later `expect_no_partial_request` opens its window at."""
    return RequestBaseline(len(_requested(page)), len(probe.responses))


def expect_no_partial_request(
    page: Page, probe: PageProbe, since: RequestBaseline = PAGE_START
) -> None:
    """Fail unless the interaction since the baseline left the server untouched."""
    sent = _requested(page)[since.sent :]
    if sent:
        requests = "\n  ".join(sent)
        pytest.fail(f"the runtime sent partial requests, expected none:\n  {requests}")
    answered = probe.partial_requests(since=since.answered)
    if answered:
        urls = "\n  ".join(response.url for response in answered)
        pytest.fail(f"the server answered partial requests:\n  {urls}")
