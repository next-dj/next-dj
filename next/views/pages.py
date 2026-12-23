"""The page view the URL router mounts, a skeleton the lifecycle participants fill.

Each feature takes part through the points its participant names.
"""

from __future__ import annotations

import time
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Final, Protocol, cast

from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404, HttpResponse
from django.http.multipartparser import MultiPartParserError

from next.bridge import drive
from next.conf.sentinels import UNSET
from next.conf.settings import refuse_mistyped
from next.deps.cache import render_dep_cache
from next.deps.runner import run_segment
from next.deps.scope import render_scope
from next.diagnostics import degraded_status, watch_degraded
from next.introspect import is_coroutine_callable
from next.lifecycle import PageCall, ResponseSource, lifecycle
from next.pages.access import Admitted, page_access, routed
from next.pages.boundaries import Caught, boundary_scope
from next.pages.graph import GuardAnswer
from next.pages.loaders import load_page_module, load_python_module_memo, serves
from next.pages.manager import Built
from next.pages.protocol import page_protocol
from next.pages.responses import (
    finish_response,
    finish_zone_response,
    never_store,
    prepare_page_render,
    response_policy,
    zone_policy,
)
from next.partial.headers import partial_intent, set_partial_vary
from next.partial.intercept import intercept_refused
from next.partial.stream import owned
from next.requests import RequestKind
from next.transactions import skip_atomic_requests
from next.utils import exception_response

from .kinds import forget_kind, page_classifier
from .plan import PagePlans


if TYPE_CHECKING:
    import types
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from pathlib import Path

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase
    from django.template import Template

    from next.lifecycle import Gates, Points
    from next.pages.loaders import BoundaryChain
    from next.pages.manager import Page
    from next.pages.manager.bodies import BodyResolution
    from next.pages.responses import ResponsePolicy

    type Classify = Callable[[HttpRequest], RequestKind]


_SUCCESS: Final = range(200, 300)
_PAIR: Final = 2
_ANSWERED: Final = (
    Http404,
    PermissionDenied,
    BadRequest,
    SuspiciousOperation,
    MultiPartParserError,
)
"""The errors Django answers with a 4xx, which a kind whose gates shape one answers."""


@dataclass(frozen=True, slots=True)
class _Prepared:
    """What resolving a `render()` body hands the template render.

    A `Caught` outcome stands for a body or a context that failed inside a boundary,
    and an async page resolves its policy and context in the same drive.
    """

    outcome: BodyResolution | Caught
    policy: ResponsePolicy | None = None
    built: Built | None = None
    started: float | None = None


class _RoutedPageView(Protocol):
    """A page view carrying the `page.py` path form dispatch maps an origin URL to.

    `next_protocol` says whether the page is in the protocol. `LoginRequiredMiddleware`
    reads `login_required` off a view, and `CommonMiddleware` `should_append_slash`.
    """

    next_page_path: Path
    next_protocol: bool
    login_required: bool
    should_append_slash: bool

    def __call__(self, request: HttpRequest, **kwargs: object) -> HttpResponseBase: ...


def _inside[R](
    openings: tuple[Callable[[PageCall], AbstractContextManager[object]], ...],
    call: PageCall,
    run: Callable[[], R],
) -> R:
    """Return what `run` returns inside every block of `openings`, first outermost.

    One or two blocks nest as plain `with` statements, which costs no stack object.
    """
    count = len(openings)
    if count == 0:
        return run()
    if count == 1:
        with openings[0](call):
            return run()
    if count == _PAIR:
        first, second = openings
        with first(call), second(call):
            return run()
    with ExitStack() as stack:
        for opening in openings:
            stack.enter_context(opening(call))
        return run()


def _called(
    request: HttpRequest, file_path: Path, kwargs: dict[str, object], classify: Classify
) -> PageCall:
    """Return the call of one request, its kind and purpose noted on it."""
    refuse_mistyped()
    watch_degraded()
    kind = classify(request)
    return PageCall(request, file_path, kwargs, kind, render_dep_cache(request))


def _admission(page: Page, call: PageCall, gates: Gates) -> HttpResponseBase | None:
    """Settle every decision a request meets ahead of its render, `None` to serve it.

    It runs before the page is read and before the transaction opens. The access comes
    first, so a hidden page never answers with what a gate preempts.
    """
    for pick in gates.pick:
        pick(call)
    denied = _denied(page, call, gates)
    if denied is not None:
        return denied
    for preempt in gates.preempt:
        early = preempt(call)
        if early is not None:
            return early
    return None


def _denied(page: Page, call: PageCall, gates: Gates) -> HttpResponseBase | None:
    """Return the refusal of the access of `call.served`, `None` when it admits.

    Django answers the 404 of the page itself as it does a missing address, and no
    refusal of an intercept over the page tells that it hides.
    """
    visit = gates.visit
    served = call.served
    outcome = page.admits(
        served,
        call.request,
        call.kwargs,
        call.dep_cache,
        visit_url=UNSET if visit is None else visit(call),
    )
    if isinstance(outcome, Admitted):
        return None
    page.announce(call.request, outcome)
    own = served == call.file_path
    if not own:
        intercept_refused(call.request, call.file_path, outcome)
    hidden = outcome.error if own else _target_error(page, call)
    if isinstance(hidden, Http404):
        forget_kind(call.request)
        raise hidden
    denial = page.refusal_response(call.request, outcome)
    if not own:
        set_partial_vary(denial)
    return _refusal(call, gates, denial)


def _target_error(page: Page, call: PageCall) -> Exception | None:
    """Return the error the page under a refusing intercept raises for its access."""
    target = page.admits(call.file_path, call.request, call.kwargs, call.dep_cache)
    return None if isinstance(target, Admitted) else target.error


def _refusal(
    call: PageCall, gates: Gates, denial: HttpResponseBase
) -> HttpResponseBase:
    """Return `denial`, never stored and shaped by every gate of the kind."""
    never_store(denial)
    for refuse in gates.refuse:
        denial = refuse(call, denial)
    return denial


def _raised(call: PageCall, gates: Gates, error: Exception) -> HttpResponseBase:
    """Answer an error the page raised past admission as the refusal of its kind.

    Django answers a kind no gate shapes, and a 404 of a kind the page itself serves.
    """
    missing = isinstance(error, Http404)
    if not gates.refuse or (missing and not gates.serves):
        if missing:
            forget_kind(call.request)
        raise error
    if isinstance(error, GuardAnswer):
        return _refusal(call, gates, error.response)
    return _refusal(call, gates, exception_response(call.request, error))


def _policy(
    page: Page, call: PageCall, response: HttpResponseBase | None = None
) -> ResponsePolicy:
    """Return the response policy of a full page and prepare its render by it."""
    request = call.request
    policy = response_policy(
        page,
        call.file_path,
        request,
        url_kwargs=call.kwargs,
        dep_cache=call.dep_cache,
        response=response,
    )
    prepare_page_render(policy, request)
    return policy


def _finish(
    page: Page, call: PageCall, points: Points, response: HttpResponseBase
) -> HttpResponseBase:
    """Set the page headers on `response`, then pass it through every finish point.

    What `render()` built varies on the partial headers once stored, a zone never is.
    """
    request, kind, policy = call.request, call.kind, call.policy
    built = call.source is ResponseSource.BUILT
    if kind is RequestKind.ZONE:
        finish_zone_response(response, zone_policy(page, call.file_path), request)
        if built:
            never_store(response)
            set_partial_vary(response)
    elif policy is None:
        pass
    elif kind is RequestKind.NAVIGATE and not built:
        _failed(response)
        finish_zone_response(response, policy, request)
    else:
        finish_response(response, policy, request, call.file_path)
        if kind is RequestKind.PAGE and (not built or _stored(response)):
            set_partial_vary(response)
    for finish in points.finish:
        response = finish(call, response)
    return response


def _failed(response: HttpResponseBase) -> None:
    """Give a navigation the status a document of its failed body would answer.

    A stream sent its status with the first frame, so it keeps it.
    """
    status = None if response.streaming else degraded_status()
    if status is not None:
        response.status_code = status


def _stored(response: HttpResponseBase) -> bool:
    """Whether a browser may store a successful `response` a full page returned."""
    return (
        isinstance(response, HttpResponse)
        and response.status_code in _SUCCESS
        and response.has_header("Cache-Control")
    )


def _finished(
    page: Page, call: PageCall, points: Points, response: HttpResponseBase
) -> HttpResponseBase:
    """Finish `response` in one place, closing a stream a failing step leaves behind."""
    if not response.streaming:
        return _finish(page, call, points, response)
    with owned(response):
        return _finish(page, call, points, response)


def _rendered(
    page: Page, call: PageCall, points: Points, render: Callable[[], str]
) -> HttpResponseBase:
    """Render inside the blocks, answer through the respond point, then finish."""
    html = _inside(points.block, call, render)
    respond = points.respond
    response = HttpResponse(html) if respond is None else respond(call, html)
    return _finished(page, call, points, response)


def _built(
    page: Page, call: PageCall, points: Points, response: HttpResponseBase
) -> HttpResponseBase:
    """Finish the response the `render()` of the page returned in place of a render."""
    call.source = ResponseSource.BUILT
    return _finished(page, call, points, response)


def _served(page: Page, call: PageCall, points: Points) -> HttpResponseBase:
    """Answer with the serve point inside the blocks, the page rendering nothing."""
    serve = cast("Callable[[PageCall], HttpResponseBase]", points.serve)
    response = _inside(points.block, call, partial(serve, call))
    return _finished(page, call, points, response)


def unified_view(
    page: Page,
    file_path: Path,
    module: types.ModuleType | None,
    *,
    broken_at_build: bool = False,
) -> Callable[..., HttpResponseBase]:
    """Return the static or the resolving view of a page, as its body source requires.

    Dispatch maps an origin by `next_page_path`, and a public page skips the middleware.
    A page out of the protocol answers a URL without its slash as a missing address.
    """
    access = page_access(file_path)
    settled = access.broken is None and not broken_at_build
    classify = page_classifier(file_path, settled=settled)
    render = None if module is None else getattr(module, "render", None)
    view = (
        _resolving_view(
            page,
            file_path,
            module,
            classify,
            broken_at_build=broken_at_build,
            driven=broken_at_build or is_coroutine_callable(render),
        )
        if callable(render) or broken_at_build
        else _static_view(page, file_path, classify)
    )
    tagged = cast("_RoutedPageView", view)
    tagged.next_page_path = file_path
    tagged.next_protocol = page_protocol(file_path)
    tagged.login_required = not access.rule.public
    tagged.should_append_slash = tagged.next_protocol
    return skip_atomic_requests(view)


def _static_view(
    page: Page, file_path: Path, classify: Classify
) -> Callable[..., HttpResponseBase]:
    """Return the view of a page whose body comes from files on disk.

    The body is request-independent, so the view renders the compiled template.
    An async context runs inside the render, through the bridge the server binds.
    """
    plans = PagePlans(page, file_path)

    def view(request: HttpRequest, **kwargs: object) -> HttpResponseBase:
        call = _called(request, file_path, kwargs, classify)
        gates = lifecycle.gates(call.kind)
        denied = _admission(page, call, gates)
        if denied is not None:
            return denied
        try:
            return _serve_static(page, plans, call, gates)
        except _ANSWERED as error:
            return _raised(call, gates, error)

    return view


def _serve_static(
    page: Page, plans: PagePlans, call: PageCall, gates: Gates
) -> HttpResponseBase:
    """Serve an admitted request of a page whose body is its template."""
    safe = partial_intent(call.request).safe
    if gates.serves:
        points = plans.blind().points(call.kind, safe=safe)
        return _inside(points.around, call, partial(_served, page, call, points))
    template = page.composed_template_for(call.file_path)
    plan = plans.of(template)
    points = plan.points(call.kind, safe=safe)
    plain = plan.plain and safe
    if not points.around:
        return _static(page, template, call, points, plain=plain)
    serve = partial(_static, page, template, call, points, plain=plain)
    return _inside(points.around, call, serve)


def _static(
    page: Page, template: Template, call: PageCall, points: Points, *, plain: bool
) -> HttpResponseBase:
    """Serve a page whose body is its template, straight when its plan is `plain`."""
    if points.serve is not None:
        return _served(page, call, points)
    call.policy = _policy(page, call)
    render = partial(_straight if plain else _whole, page, template, call)
    return _rendered(page, call, points, render)


def _straight(page: Page, template: Template, call: PageCall) -> str:
    """Render the template straight, or the part of it a block narrowed the call to."""
    part = template if call.part is None else call.part
    return page.render_plain(
        call.file_path, part, call.request, call.kwargs, dep_cache=call.dep_cache
    )


def _whole(page: Page, template: Template, call: PageCall) -> str:
    """Render the page in its boundaries, or the part a block narrowed the call to."""
    part = template if call.part is None else call.part
    return page.render(
        call.file_path,
        call.request,
        call.kwargs,
        dep_cache=call.dep_cache,
        template=part,
    )


def _resolving_view(
    page: Page,
    file_path: Path,
    module: types.ModuleType | None,
    classify: Classify,
    *,
    broken_at_build: bool,
    driven: bool,
) -> Callable[..., HttpResponseBase]:
    """Return the view that resolves a per-request body before composing.

    `broken_at_build` re-reads the module per request, a 404 once it has no body. An
    async `render()` and a broken module are planned blind, as their colour may move.
    """
    plans = PagePlans(page, file_path)

    def view(request: HttpRequest, **kwargs: object) -> HttpResponseBase:
        if broken_at_build and not routed(file_path):
            raise Http404
        call = _called(request, file_path, kwargs, classify)
        gates = lifecycle.gates(call.kind)
        denied = _admission(page, call, gates)
        if denied is not None:
            return denied
        active = load_python_module_memo(file_path) if broken_at_build else module
        try:
            return _serve_resolving(page, plans, active, call, gates, driven=driven)
        except _ANSWERED as error:
            return _raised(call, gates, error)

    return view


def _serve_resolving(
    page: Page,
    plans: PagePlans,
    module: types.ModuleType | None,
    call: PageCall,
    gates: Gates,
    *,
    driven: bool,
) -> HttpResponseBase:
    """Serve an admitted request of a page that resolves a per-request body."""
    safe = partial_intent(call.request).safe
    if gates.serves:
        points = plans.blind().points(call.kind, safe=safe)
        return _inside(points.around, call, partial(_served, page, call, points))
    skeleton = None if driven else page.layout_skeleton(call.file_path)
    plan = plans.blind() if skeleton is None else plans.of(skeleton[1])
    points = plan.points(call.kind, safe=safe)
    plain = plan.plain and safe
    if not points.around:
        return _resolved(page, module, skeleton, call, points, plain=plain)
    serve = partial(_resolved, page, module, skeleton, call, points, plain=plain)
    return _inside(points.around, call, serve)


def _resolved(
    page: Page,
    module: types.ModuleType | None,
    skeleton: tuple[str, BoundaryChain] | None,
    call: PageCall,
    points: Points,
    *,
    plain: bool,
) -> HttpResponseBase:
    """Resolve the body, then answer it as the plan says.

    A plain body resolves outside the page boundaries, which its plan found none of.
    """
    file_path, request = call.file_path, call.request
    if skeleton is None:
        skeleton = page.layout_skeleton(file_path)
    if plain:
        body = page.resolve_page_body(
            file_path, module, request, call.kwargs, dep_cache=call.dep_cache
        )
        return _answered(page, call, points, _Prepared(body), skeleton, plain=True)
    chain = skeleton[1]
    with boundary_scope(chain):
        if is_coroutine_callable(getattr(module, "render", None)):
            whole = points.serve is None
            prepared = drive(partial(_prepare, page, module, chain, call, whole=whole))
        else:
            outcome = page.resolve_guarded(
                file_path,
                module,
                request,
                call.kwargs,
                dep_cache=call.dep_cache,
                chain=chain,
            )
            prepared = _Prepared(outcome)
        return _answered(page, call, points, prepared, skeleton, plain=False)


def _answered(
    page: Page,
    call: PageCall,
    points: Points,
    prepared: _Prepared,
    skeleton: tuple[str, BoundaryChain],
    *,
    plain: bool,
) -> HttpResponseBase:
    """Answer a resolved body, a caught one with the error UI of its boundary."""
    outcome = call.body = prepared.outcome
    built = None if isinstance(outcome, Caught) else outcome.http_response
    if points.serve is not None:
        if built is not None:
            return _built(page, call, points, built)
        return _served(page, call, points)
    policy = prepared.policy
    call.policy = _policy(page, call, built) if policy is None else policy
    if built is not None:
        return _built(page, call, points, built)
    file_path, request, kwargs = call.file_path, call.request, call.kwargs
    render: Callable[[], str]
    if isinstance(outcome, Caught):
        render = partial(
            page.render_caught,
            file_path,
            outcome,
            request,
            kwargs,
            dep_cache=call.dep_cache,
            started=prepared.started,
            chain=skeleton[1],
        )
    elif plain:
        render = partial(
            page.render_plain,
            file_path,
            page.filled(file_path, outcome.body or "", skeleton),
            request,
            kwargs,
            dep_cache=call.dep_cache,
        )
    else:
        render = partial(
            page.render_composed,
            file_path,
            outcome.body or "",
            request,
            kwargs,
            dep_cache=call.dep_cache,
            built=prepared.built,
            skeleton=skeleton,
        )
    return _rendered(page, call, points, render)


async def _prepare(
    page: Page,
    module: types.ModuleType | None,
    chain: BoundaryChain,
    call: PageCall,
    *,
    whole: bool,
) -> _Prepared:
    """Resolve the body of an async page, its policy and context too for a whole page.

    The policy runs between the two on a blocking thread, in the order a sync page has.
    A failure a page boundary of `chain` contains ends the run with that boundary.
    """
    file_path, request, kwargs, dep_cache = (
        call.file_path,
        call.request,
        call.kwargs,
        call.dep_cache,
    )
    async with render_scope(dep_cache):
        body = page.aresolve_page_body(
            file_path, module, request, kwargs, dep_cache=dep_cache
        )
        outcome = (
            await page.acontain(chain, file_path, body) if chain.errors else await body
        )
        if not whole:
            return _Prepared(outcome)
        response = None if isinstance(outcome, Caught) else outcome.http_response
        policy = await run_segment(partial(_policy, page, call, response))
        if (
            isinstance(outcome, Caught)
            or response is not None
            or not page.awaits(file_path)
        ):
            return _Prepared(outcome, policy)
        started = time.perf_counter()
        if chain.deferred:
            built = await page.agated_context(
                file_path, request, kwargs, dep_cache=dep_cache, chain=chain
            )
        elif chain.errors:
            built = await page.aguarded_context(
                file_path, request, kwargs, dep_cache=dep_cache, chain=chain
            )
        else:
            built = await page.arender_context(
                file_path, request, kwargs, dep_cache=dep_cache
            )
        if isinstance(built, Caught):
            return _Prepared(built, policy, None, started)
        return _Prepared(outcome, policy, Built(built, started), started)


def page_view(page: Page, file_path: Path) -> Callable[..., HttpResponseBase] | None:
    """Return the view of a real or virtual page, or `None` when it has no body.

    A `page.py` whose import failed keeps a view, so each request surfaces the error.
    """
    module, error = load_page_module(file_path)
    if not serves(file_path, module, error):
        return None
    return unified_view(page, file_path, module, broken_at_build=error is not None)


__all__ = ["page_view", "unified_view"]
