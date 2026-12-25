"""Runtime ports letting an area call another one without importing it."""

from __future__ import annotations

import time
from concurrent import futures
from contextlib import nullcontext
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Protocol, override

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse


if TYPE_CHECKING:
    from asyncio import AbstractEventLoop
    from collections.abc import Callable, Collection, Iterator, Mapping, MutableMapping
    from concurrent.futures import Future
    from contextlib import AbstractContextManager
    from pathlib import Path
    from queue import SimpleQueue

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase
    from django.template import Context
    from django.template.base import NodeList, Parser
    from django.urls import URLPattern

    from next.assets import AssetCollector
    from next.boundaries.calls import DeferredCall
    from next.components.info import ComponentInfo
    from next.components.trip import TripInput
    from next.pages import Page
    from next.pages.access import PageRefusal
    from next.urlconfs import Urlconf
    from next.urls import PageBackend, RouteManager, URLPatternParser
    from next.urls.routes import PageRoute
    from next.utils import PageRoot


class PortSlot[T]:
    """Holds the port implementation `AppConfig.ready` binds, which a test may swap."""

    __slots__ = ("_impl", "_subject")

    def __init__(self, subject: str) -> None:
        """Start unbound under the name an early read is reported against."""
        self._impl: T | None = None
        self._subject = subject

    def set(self, impl: T) -> None:
        """Bind the implementation composed in `AppConfig.ready`."""
        self._impl = impl

    def get(self) -> T:
        """Return the bound implementation."""
        if self._impl is None:
            raise ImproperlyConfigured(self._unbound_message())
        return self._impl

    def peek(self) -> T | None:
        """Return the bound implementation, `None` before the app is ready."""
        return self._impl

    def _unbound_message(self) -> str:
        """Spell the failure of a slot read before the app finished starting."""
        return (
            f"The {self._subject} is unbound, which means the next app never "
            "finished starting. NextFrameworkConfig.ready() binds it."
        )


class ActionOwners(Protocol):
    """The `page.py` files an `@action` of their directory answers to.

    `next.forms` imports `next.pages`, so the page checks read the actions through this.
    """

    def page_files(self) -> Collection[Path]:
        """Return the `page.py` path of each directory whose files declare an action."""


class PageScan(Protocol):
    """The page-tree scan the checks and the discovery helpers run.

    `next.pages.scan` imports `next.discovery`, so discovery reaches the scan here.
    """

    def load_scanned_page_modules(
        self, route_manager: RouteManager
    ) -> list[tuple[str, Path]]:
        """Execute every routed `page.py`, answering the ones that loaded."""


class RouteAccess(Protocol):
    """The import seam `next.urls` opens for an area that cannot import it.

    `next.urls` imports `next.pages`, so the watcher and checks reach back through this.
    """

    def create_backend(self, config: dict[str, Any]) -> PageBackend:
        """Return the page backend one `PAGE_BACKENDS` entry names."""

    def create_manager(self) -> RouteManager:
        """Return a fresh manager over every configured page backend."""

    def url_parser(self) -> URLPatternParser:
        """Return the parser the file router routes bracket segments through."""

    def page_routes(self, root: PageRoot, trail: str) -> tuple[PageRoute, ...]:
        """Return the route of the page under each address of its tree.

        The order is that of the addresses, and a refused trail has none.
        """

    def answers_in(self, directory: Path, urlconf: Urlconf | None) -> bool:
        """Return whether a page tree over `directory` answers in `urlconf`.

        An endpoint of `next.urls` asks, so a tree `next.urls` routes answers beside it.
        """

    def publish_intercepts(self) -> None:
        """Publish the intercepts of every page tree the live routers route."""


class PageViews(Protocol):
    """Builds the view a routed page answers with.

    `next.views` sits above `next.urls`, so the file router reaches the factory here.
    """

    def __call__(
        self, page: Page, file_path: Path, /
    ) -> Callable[..., HttpResponseBase] | None:
        """Return the view of the page at `file_path`, `None` when it has no body."""


class Assets(Protocol):
    """The asset-manager surface one page render calls.

    `next.assets` imports `next.pages`, so the render path reaches back through this.
    """

    def create_collector(self) -> AssetCollector:
        """Return a fresh sink for the assets one render references."""

    def discover_page_assets(self, file_path: Path, collector: AssetCollector) -> None:
        """Collect the assets co-located with one page."""

    def collect_component_assets(
        self, info: ComponentInfo, collector: AssetCollector | None
    ) -> None:
        """Collect the assets co-located with one composite component."""

    def inject(
        self,
        html: str,
        collector: AssetCollector,
        *,
        page_path: Path,
        request: HttpRequest | None,
    ) -> str:
        """Replace every placeholder token in `html` with rendered tags."""

    def runtime_loads(self) -> bool:
        """Return whether a page loads the runtime script, which every retry needs."""


class SeoRoutes(Protocol):
    """The routes the seo area adds to the lazy urlpatterns.

    `next.seo` imports `next.urls`, so `next.urls` reads the SEO routes through this.
    """

    def patterns(self) -> list[URLPattern]:
        """Return the SEO routes whose source exists, placed after every page route."""


class FormRoutes(Protocol):
    """The URL patterns the form backends serve.

    The forms area imports the pages package, which loads the URL checks that read this.
    """

    def __iter__(self) -> Iterator[URLPattern]:
        """Yield the URL patterns of every form backend."""


class ScriptRender(Protocol):
    """One page injection as the page script providers read it.

    `entries` holds the request entries every provider added, once all of them ran.
    """

    @property
    def request(self) -> HttpRequest | None:
        """Return the request the page answers, `None` for a render without one."""

    @property
    def page_path(self) -> Path | None:
        """Return the `page.py` the render belongs to, `None` outside a page."""

    @property
    def collector(self) -> AssetCollector:
        """Return the collector holding the assets and notes of the render."""

    @property
    def runtime(self) -> bool:
        """Return whether the page loads the runtime from its scripts placeholder."""

    @property
    def streams(self) -> bool:
        """Return whether the page writes its deferred boundaries after the shell."""

    @property
    def entries(self) -> Mapping[str, object]:
        """Return the request payload entries the providers added."""

    def nonce(self) -> str | None:
        """Return the request nonce, minted by the first call."""

    def bundle_url(self, name: str) -> str | None:
        """Return the URL of the declared bundle `name`, `None` if storage lacks it."""


_NO_ENTRIES: Mapping[str, object] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class ScriptShare:
    """What one provider adds to the head, init payload and bundles of one render.

    `shared` holds encoded entries every request of one configuration repeats, which
    the injector escapes once, and `entries` the values of this request alone. `before`
    writes markup ahead of the init script, which the runtime may read as it boots.
    """

    head: str = ""
    entries: Mapping[str, object] = _NO_ENTRIES
    shared: str = ""
    before: Callable[[str | None], str] | None = None
    eager: tuple[str, ...] = ()
    bundles: tuple[str, ...] = ()
    listed: frozenset[str] = frozenset()
    enclose: Callable[[str], str] | None = None
    finish: Callable[[str], str] | None = None
    stylesheet: str = ""


class PageScripts(Protocol):
    """One area's part in the head, init payload and bundles of every page render.

    `next.assets` sits below the features, so the injector reads them through this.
    """

    @property
    def name(self) -> str:
        """Return the name the list keys the provider by."""

    @property
    def priority(self) -> int:
        """Return the rank the injector runs it by, the lowest first."""

    @property
    def keys(self) -> frozenset[str]:
        """Return the init-payload keys it writes, which page context may not use."""

    def applies(self) -> bool:
        """Return whether it takes part in any render under the loaded settings."""

    def share(self, render: ScriptRender, /) -> ScriptShare | None:
        """Return what it adds to `render`, `None` for nothing."""


class Ranked(Protocol):
    """An implementation a `PortList` keys by name and orders by rank."""

    @property
    def name(self) -> str:
        """Return the name a later registration replaces it under."""

    @property
    def priority(self) -> int:
        """Return the rank it runs by, the lowest first."""


class PortList[T: Ranked]:
    """Holds the ranked implementations `AppConfig.ready` registers, in run order.

    Equal ranks keep their registration order, and `version` moves on every change.
    """

    __slots__ = ("_items", "_version")

    def __init__(self) -> None:
        """Start empty, as a render before the app is ready takes no part from any."""
        self._items: tuple[T, ...] = ()
        self._version = 0

    @property
    def version(self) -> int:
        """Return the counter every registration and reset moves."""
        return self._version

    def __iter__(self) -> Iterator[T]:
        """Yield the implementations in run order."""
        return iter(self._items)

    def register(self, impl: T) -> None:
        """Add `impl` in its rank, or put it in the place of the one of its name."""
        kept = [item for item in self._items if item.name != impl.name]
        kept.append(impl)
        self._items = tuple(sorted(kept, key=_rank))
        self._version += 1

    def reset(self) -> None:
        """Drop every implementation."""
        self._items = ()
        self._version += 1


def _rank(item: Ranked) -> int:
    """Return the rank of one listed implementation."""
    return item.priority


class DeferralSink(Protocol):
    """Where a deferred component call goes, and how a render settles what it queued.

    `next.defer` sits above the tags and the render paths, so they reach it here.
    """

    def queue(self, context: Context, call: DeferredCall) -> str:
        """Take one deferred call and return the text the render holds in its place."""

    def inline(self, context: Context, call: DeferredCall) -> str:
        """Render one call in place inside its settled wrapper."""

    def retry(self, request: object, trip: TripInput) -> str:
        """Return the token attributes a failed plain call retries with, or nothing."""

    def assembled(
        self,
        render: Callable[[], str],
        *,
        collector: AssetCollector | None,
        request: HttpRequest | None,
        context: MutableMapping[str, object] | None = None,
    ) -> str:
        """Return what `render` renders with every deferred call it queued settled."""


class ServerLoad(Protocol):
    """How far the deferred work of this process lags, which a prefetch shed reads.

    `next.defer` sits beside `next.router`, so the router reads the pool here.
    """

    def backlog(self) -> float | None:
        """Return the wait of the oldest queued job, `None` while within its timeout."""


class RouterStamp(Protocol):
    """Tells the runtime on an action response that a login or a logout ended a session.

    `next.router` sits above `next.forms`, so a form or action response reaches it here.
    """

    def __call__(
        self, response: HttpResponseBase, request: HttpRequest, /
    ) -> HttpResponseBase:
        """Return `response`, with `X-Next-Router: clear` when `request` clears."""


class ZoneMarking(Protocol):
    """Binds the active-link pass over the zone HTML an action response renders.

    `next.router` sits above `next.forms`, so the action dispatch reaches it here.
    """

    def __call__(
        self, request: HttpRequest, path: str | None = None, /
    ) -> AbstractContextManager[None]:
        """Return the block marking zone HTML for `path`, else for the form's page."""


class PendingAnswer(Protocol):
    """Answers a submission whose first run under the same key is still under way.

    `next.partial` sits above `next.forms`, so the action dispatch reaches it here.
    """

    def __call__(self, request: HttpRequest, /) -> HttpResponse:
        """Return the envelope that changes nothing, which the client applies as is."""


class ServedPage(Protocol):
    """Picks the page serving the zones a request names and announces its refusal.

    `next.partial` sits above `next.forms`, so the action dispatch reaches it here.
    """

    def pick(self, request: HttpRequest, page_path: Path, /) -> Path:
        """Return the intercept serving the zones of `request`, else `page_path`."""

    def refused(
        self, request: HttpRequest, target: Path, refusal: PageRefusal, /
    ) -> None:
        """Announce that the intercept serving over `target` refused `request`."""


class PagePass(Protocol):
    """Rewrites the HTML of a page render before its collector is final.

    `next.assets` sits below the features, so the injector runs them through this.
    """

    @property
    def name(self) -> str:
        """Return the name the list keys the pass by."""

    @property
    def priority(self) -> int:
        """Return the rank the injector runs it by, the lowest first."""

    def __call__(
        self, html: str, collector: AssetCollector, request: HttpRequest | None, /
    ) -> str:
        """Return `html` rewritten, the assets its additions need in `collector`."""


class TemplatePass(Protocol):
    """Rewrites the nodes of a held framework template while it compiles.

    `next.views` sits above the kernel that compiles templates, so they run it here.
    """

    def __call__(self, nodelist: NodeList, parser: Parser, /) -> None:
        """Rewrite `nodelist`, noting what it found under its key in `extra_data`."""


class Timer(Protocol):
    """A call a clock holds until its instant comes, dropped by `cancel`."""

    def cancel(self) -> None:
        """Drop the call unless it already ran."""


class Clock(Protocol):
    """The time every deadline, timer and elapsed span of the framework reads.

    Instants are seconds on one scale, so a deadline stamped anywhere compares anywhere.
    """

    def now(self) -> float:
        """Return the current instant."""

    def wait(self, future: Future[Any], until: float | None) -> None:
        """Block until `future` is done or the instant `until` passes, `None` never."""

    def take[T](
        self, queue: SimpleQueue[T], until: float | None, wake: Callable[[], object]
    ) -> T:
        """Return the next item of `queue`, raising `Empty` once `until` passed.

        `wake` puts an item on `queue`, which a clock with no OS timeout calls then.
        """

    def call_at[*Ts](
        self,
        loop: AbstractEventLoop,
        at: float,
        callback: Callable[[*Ts], object],
        *args: *Ts,
    ) -> Timer:
        """Run `callback(*args)` on `loop` once the instant `at` comes."""


class SystemClock(Clock):
    """The monotonic clock, its waits bounded by OS timeouts.

    The asyncio loops read the same clock, though each may count from its own epoch.
    """

    __slots__ = ()

    now = staticmethod(time.monotonic)

    @override
    def wait(self, future: Future[Any], until: float | None) -> None:
        """Block until `future` is done or the instant `until` passes, `None` never."""
        timeout = None if until is None else max(0.0, until - time.monotonic())
        futures.wait((future,), timeout)

    @override
    def take[T](
        self, queue: SimpleQueue[T], until: float | None, wake: Callable[[], object]
    ) -> T:
        """Return the next item of `queue`, raising `Empty` once `until` passed.

        The OS timeout ends the wait, so `wake` stays uncalled.
        """
        if until is None:
            return queue.get()
        return queue.get(timeout=max(0.0, until - time.monotonic()))

    @override
    def call_at[*Ts](
        self,
        loop: AbstractEventLoop,
        at: float,
        callback: Callable[[*Ts], object],
        *args: *Ts,
    ) -> Timer:
        """Run `callback(*args)` on `loop` once the instant `at` comes."""
        return loop.call_at(loop.time() + at - time.monotonic(), callback, *args)


action_owners_slot = PortSlot["ActionOwners"]("action owners port")
clock_slot = PortSlot["Clock"]("clock port")
deferrals_slot = PortSlot["DeferralSink"]("deferrals port")
form_routes_slot = PortSlot["FormRoutes"]("form routes port")
page_scan_slot = PortSlot["PageScan"]("page scan port")
page_views_slot = PortSlot["PageViews"]("page views port")
route_access_slot = PortSlot["RouteAccess"]("route access port")
router_stamp_slot = PortSlot["RouterStamp"]("router stamp port")
zone_marking_slot = PortSlot["ZoneMarking"]("zone marking port")
pending_answer_slot = PortSlot["PendingAnswer"]("pending answer port")
served_page_slot = PortSlot["ServedPage"]("served page port")
seo_routes_slot = PortSlot["SeoRoutes"]("seo routes port")
server_load_slot = PortSlot["ServerLoad"]("server load port")
assets_slot = PortSlot["Assets"]("assets port")
template_pass_slot = PortSlot["TemplatePass"]("template pass port")

page_scripts = PortList["PageScripts"]()
"""The providers of every page head and init payload, ranked."""

page_passes = PortList["PagePass"]()
"""The passes rewriting every page render before its collector is final, ranked."""


def render_deferred(
    render: Callable[[], str],
    *,
    collector: AssetCollector | None,
    request: HttpRequest | None,
    context: MutableMapping[str, object] | None = None,
) -> str:
    """Run `render` through the bound deferral sink, plainly when none is bound.

    Unbound, every deferred call it meets renders in place, one after another.
    """
    sink = deferrals_slot.peek()
    if sink is None:
        return render()
    return sink.assembled(render, collector=collector, request=request, context=context)


_SYSTEM_CLOCK: Final = SystemClock()


def current_clock() -> Clock:
    """Return the bound clock, the system clock before the app is ready.

    The kernel drives coroutines before `ready()`, so its deadlines read this then.
    """
    bound = clock_slot.peek()
    return _SYSTEM_CLOCK if bound is None else bound


def stamp_router(response: HttpResponseBase, request: HttpRequest) -> HttpResponseBase:
    """Set the `clear` of `request` through the bound stamp, nothing when unbound."""
    stamp = router_stamp_slot.peek()
    return response if stamp is None else stamp(response, request)


def pending_answer(request: HttpRequest) -> HttpResponse:
    """Return the bound protocol's answer to a pending submission, empty unbound."""
    answer = pending_answer_slot.peek()
    return HttpResponse(b"") if answer is None else answer(request)


def server_backlog() -> float | None:
    """Return the backlog the bound server load reports, `None` when none is bound."""
    load = server_load_slot.peek()
    return None if load is None else load.backlog()


def marked_zones(
    request: HttpRequest, path: str | None = None
) -> AbstractContextManager[None]:
    """Return the block the bound zone marking opens for `path`, plain when unbound."""
    marking = zone_marking_slot.peek()
    return nullcontext() if marking is None else marking(request, path)


__all__ = [
    "ActionOwners",
    "Assets",
    "Clock",
    "DeferralSink",
    "FormRoutes",
    "PagePass",
    "PageScan",
    "PageScripts",
    "PageViews",
    "PendingAnswer",
    "PortList",
    "PortSlot",
    "Ranked",
    "RouteAccess",
    "RouterStamp",
    "ScriptRender",
    "ScriptShare",
    "SeoRoutes",
    "ServedPage",
    "ServerLoad",
    "SystemClock",
    "TemplatePass",
    "Timer",
    "ZoneMarking",
    "action_owners_slot",
    "assets_slot",
    "clock_slot",
    "current_clock",
    "deferrals_slot",
    "form_routes_slot",
    "marked_zones",
    "page_passes",
    "page_scan_slot",
    "page_scripts",
    "page_views_slot",
    "pending_answer",
    "pending_answer_slot",
    "render_deferred",
    "route_access_slot",
    "router_stamp_slot",
    "seo_routes_slot",
    "served_page_slot",
    "server_backlog",
    "server_load_slot",
    "stamp_router",
    "template_pass_slot",
    "zone_marking_slot",
]
