"""Routing of one action outcome to the patch envelope that answers it."""

from typing import TYPE_CHECKING

from django.contrib.messages import get_messages
from django.http import HttpResponse, HttpResponseBase, HttpResponseRedirect

from next.deps import render_dep_cache
from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.responses import ActionOutcome, ActionOutcomeKind
from next.forms.uid import FORM_ORIGIN_OVERRIDE_KEY
from next.pages import page as page_manager
from next.pages.access import PageRefusal
from next.partial import keys
from next.partial.headers import (
    carried,
    partial_intent,
    set_partial_vary,
    split_names,
    vary_on,
)
from next.partial.intercept import served_page
from next.partial.patches import Patches, PatchResponse, finished_zone, redirected
from next.partial.render import render_zone
from next.utils import redirects
from next.wire import RESPONSE_ACTION, RESPONSE_FORM

from .csrf import csrf_rotated
from .responses import envelope_response
from .scrub import form_meta
from .targets import (
    form_zone,
    origin_target,
    resolve_step_target,
    served_target,
    should_push_steps,
    zone_overrides,
)


if TYPE_CHECKING:
    from pathlib import Path

    from django.http import HttpRequest

    from next.forms.backends import FormActionBackend


_MESSAGE_VARIANTS: dict[str, str] = {
    "debug": "info",
    "info": "info",
    "success": "success",
    "warning": "warning",
    "error": "error",
}

_RESENT = frozenset({307, 308})
"""The redirect statuses that keep the method and the body of the request."""


def shape_partial(
    backend: "FormActionBackend", request: "HttpRequest", outcome: ActionOutcome
) -> HttpResponseBase:
    """Shape one action outcome as a patch envelope for a partial request.

    The rotation marker is read before a re-render mints a token.
    """
    rotated = csrf_rotated(request)
    if outcome.kind == ActionOutcomeKind.INVALID:
        return _shape_invalid(backend, request, outcome, rotated=rotated)
    if outcome.kind == ActionOutcomeKind.WIZARD_ADVANCE:
        return _shape_advance(backend, request, outcome, rotated=rotated)
    if outcome.kind == ActionOutcomeKind.DENIED:
        return _shape_denied(request, outcome, rotated=rotated)
    return _shape_result(backend, request, outcome, rotated=rotated)


def drain_messages(request: "HttpRequest", patches: Patches) -> Patches:
    """Drain pending contrib.messages into toast patches.

    Iterating `get_messages` marks them read, so a full navigation does not replay.
    """
    for message in get_messages(request):
        variant = _MESSAGE_VARIANTS.get(message.level_tag, "info")
        patches.toast(str(message), variant=variant)
    return patches


def _shape_invalid(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: ActionOutcome,
    *,
    rotated: bool,
) -> HttpResponse:
    """Shape an invalid submission as a patch addressing only the failed form.

    A named zone re-renders with the bound form, else `extract: true` trims it by uid.
    """
    patches = Patches(request)
    form = outcome.form
    uid = outcome.uid or ""
    page_path = served_target(request, outcome.page_path)
    zone = form_zone(request, page_path)
    if zone is not None:
        overrides = zone_overrides(form, outcome.wizard, outcome.action_name)
        patches.morph(zone=zone, overrides=overrides)
    else:
        html = backend.render_invalid_page(
            request,
            outcome.action_name,
            form,
            page_path,
            outcome.url_kwargs,
            uid=outcome.uid,
        )
        patches.morph_form(uid, html)
    if form is not None:
        patches.set_form(form_meta(uid, form))
    response = envelope_response(patches, request=request, rotated=rotated)
    response[RESPONSE_FORM] = "invalid"
    if outcome.uid:
        response[RESPONSE_ACTION] = outcome.uid
    return response


def _shape_advance(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: ActionOutcome,
    *,
    rotated: bool,
) -> HttpResponse:
    """Shape a wizard step advance as a master-zone morph, never a redirect.

    The next step renders on the page serving the zones, and its denial redirects.
    """
    wizard = outcome.wizard
    redirect_to = outcome.redirect_to
    if redirect_to is None:
        response = HttpResponse(status=204)
        set_partial_vary(response)
        return response
    if wizard is None:
        return _step_redirect(redirect_to)
    target = resolve_step_target(request, redirect_to)
    if target is None:
        return _step_redirect(redirect_to)
    step_page, url_kwargs = target
    # The step URL comes from the posted origin, so only the wizard's own page morphs.
    if step_page != outcome.page_path:
        return _step_redirect(redirect_to)
    page_path = served_page(request, step_page)
    if _step_denies(request, page_path, url_kwargs, redirect_to):
        return _step_redirect(redirect_to)
    next_wizard = type(wizard)(
        request=request, url_kwargs=url_kwargs, base_path=redirect_to
    )
    form = next_wizard.current_form()
    patches = Patches(request)
    overrides = zone_overrides(form, next_wizard, outcome.action_name)
    # The hidden _next_form_origin must carry the next step URL, not the current one.
    overrides[FORM_ORIGIN_OVERRIDE_KEY] = redirect_to
    zone = form_zone(request, page_path)
    if zone is not None:
        _advance_zone(patches, page_path, zone, request, url_kwargs, overrides)
    else:
        html = backend.render_invalid_page(
            request,
            outcome.action_name,
            form,
            page_path,
            url_kwargs,
            overrides=overrides,
            uid=outcome.uid,
        )
        patches.morph_form(outcome.uid or "", html)
    if should_push_steps(wizard):
        patches.push_url(redirect_to)
    return envelope_response(patches, request=request, rotated=rotated)


def _step_redirect(redirect_to: str) -> HttpResponse:
    """Return the plain step redirect a client without the runtime follows."""
    response = HttpResponseRedirect(redirect_to)
    set_partial_vary(response)
    return response


def _step_denies(
    request: "HttpRequest",
    page_path: "Path",
    url_kwargs: dict[str, object],
    step_url: str,
) -> bool:
    """Return True when the page of the next step refuses a visit of `step_url`."""
    outcome = page_manager.admits(
        page_path, request, url_kwargs, render_dep_cache(request), visit_url=step_url
    )
    return isinstance(outcome, PageRefusal)


def _advance_zone(
    patches: Patches,
    page_path: "Path",
    zone: str,
    request: "HttpRequest",
    url_kwargs: dict[str, object],
    overrides: dict[str, object],
) -> None:
    """Render the next step's zone and morph it with its co-located assets.

    Renders directly since the step lives on a foreign page, forwarding its assets.
    """
    result = render_zone(
        page_path, (zone,), request, url_kwargs=url_kwargs, overrides=overrides
    )
    patches.morph({keys.ZONE: zone}, finished_zone(result.html[zone]))
    patches.absorb_zone_result(result)


def _shape_result(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: ActionOutcome,
    *,
    rotated: bool,
) -> HttpResponseBase:
    """Shape a successful outcome, packing redirects and the success funnel.

    A `None` result runs the success funnel, and any other response passes as is.
    """
    raw = outcome.raw
    if isinstance(raw, PatchResponse):
        return raw
    if raw is None:
        return _success_funnel(backend, request, outcome, rotated=rotated)
    if (
        isinstance(raw, HttpResponseBase)
        and redirects(raw)
        and not _sends_body_again(request, raw)
    ):
        return _redirect_as_visit(request, raw, rotated=rotated)
    return FormActionDispatch.shape_response(backend, request, outcome)


def _sends_body_again(request: "HttpRequest", redirect: HttpResponseBase) -> bool:
    """Whether a 307 or a 308 has the runtime post the body again to this origin.

    A visit is a GET and drops the body, but it alone reaches another origin.
    """
    if redirect.status_code not in _RESENT:
        return False
    (visit,) = redirected(request, redirect["Location"]).envelope().ops
    return str(visit.extras["href"]).startswith("/")


def _shape_denied(
    request: "HttpRequest", outcome: ActionOutcome, *, rotated: bool
) -> HttpResponse:
    """Shape the redirect of a denied action as a visit marked `refused`.

    A validate pass gets no operation, as a check in the background moves no page.
    """
    if partial_intent(request).validate_fields:
        sent = envelope_response(Patches(request), request=request, rotated=rotated)
        return _in_place_of(outcome.raw, sent)
    return _redirect_as_visit(request, outcome.raw, rotated=rotated, refused=True)


def _redirect_as_visit(
    request: "HttpRequest",
    redirect: HttpResponseBase,
    *,
    rotated: bool,
    refused: bool = False,
) -> HttpResponse:
    """Pack a redirect into a `visit`, full-navigating external hosts.

    A `Location` that is no http or https URL raises `UnsafeHrefError`, a 400.
    """
    patches = redirected(request, redirect["Location"], refused=refused)
    sent = envelope_response(patches, request=request, rotated=rotated)
    return _in_place_of(redirect, sent)


def _in_place_of(redirect: HttpResponseBase, sent: HttpResponse) -> HttpResponse:
    """Return the envelope with what the redirect carried, the `Vary` of both joined."""
    vary_on(sent, split_names(redirect.get("Vary")))
    carried(sent, redirect)
    del sent["Location"]
    return sent


def _success_funnel(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: ActionOutcome,
    *,
    rotated: bool,
) -> HttpResponse:
    """Morph the form in place on a None result and drain messages to toasts."""
    page_path, url_kwargs = origin_target(request)
    patches = Patches(request)
    uid = outcome.uid or ""
    zone = form_zone(request, page_path)
    if zone is not None:
        patches.morph(zone=zone)
    else:
        html = backend.render_invalid_page(
            request, outcome.action_name, None, page_path, url_kwargs, uid=outcome.uid
        )
        patches.morph_form(uid, html)
    drain_messages(request, patches)
    return envelope_response(patches, request=request, rotated=rotated)
