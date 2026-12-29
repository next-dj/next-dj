"""Routing of one action outcome to the patch envelope that answers it."""

from contextlib import contextmanager
from typing import TYPE_CHECKING, Final, cast
from urllib.parse import urlsplit

from django.contrib.messages import get_messages
from django.contrib.messages.storage.base import BaseStorage
from django.http import HttpResponse, HttpResponseBase, HttpResponseRedirect

from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.responses import ActionOutcome, ActionOutcomeKind
from next.forms.origin import resolve_url_to_match
from next.forms.rendering import render_origin_page
from next.pages import page as page_manager
from next.pages.access import PageRefusal
from next.pages.grants import admitted_visit
from next.partial import keys
from next.partial.headers import carried_redirect, partial_intent, set_partial_vary
from next.partial.intercept import served_page
from next.partial.patches import Patches, PatchResponse, finished_zone, redirected
from next.partial.render import render_zone
from next.utils import redirects
from next.wire import FORM_RUNNING, RESPONSE_ACTION, RESPONSE_FORM

from .csrf import csrf_rotated
from .responses import envelope_response
from .scrub import form_meta
from .targets import (
    form_zone,
    origin_target,
    served_target,
    should_push_steps,
    zone_overrides,
)


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from django.http import HttpRequest

    from next.forms.backends import FormActionBackend
    from next.forms.origin import OriginMatch
    from next.forms.wizard import FormWizard


_MESSAGE_VARIANTS: dict[str, str] = {
    "debug": "info",
    "info": "info",
    "success": "success",
    "warning": "warning",
    "error": "error",
}

_RESENT = frozenset({307, 308})
"""The redirect statuses that keep the method and the body of the request."""

_CONFLICT: Final = 409
_RETRY_AFTER: Final = "1"
"""The seconds after which a repeat of a press under way is worth sending again."""


def shape_partial(
    backend: "FormActionBackend", request: "HttpRequest", outcome: ActionOutcome
) -> HttpResponseBase:
    """Shape one action outcome as a patch envelope for a partial request.

    The rotation marker is read before a re-render mints a token.
    """
    rotated = csrf_rotated(request)
    if outcome.kind == ActionOutcomeKind.INVALID:
        return _shape_invalid(backend, request, outcome, rotated=rotated)
    if outcome.kind == ActionOutcomeKind.RUNNING:
        return _shape_running(backend, request, outcome, rotated=rotated)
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


@contextmanager
def _messages_watched(request: "HttpRequest") -> "Iterator[None]":
    """Forget any earlier read of the messages, so `used` tells of the render inside.

    `_toast_messages` reads them after it, and a render that raises restores the mark.
    """
    storage = get_messages(request)
    if not isinstance(storage, BaseStorage):
        yield
        return
    read, storage.used = storage.used, False
    try:
        yield
    except BaseException:
        storage.used = storage.used or read
        raise


def _toast_messages(request: "HttpRequest", patches: Patches, zone: str | None) -> None:
    """Toast the pending messages, unless the `zone` just rendered printed them.

    A page rendered for its form alone keeps nothing it printed around the form.
    """
    if zone is None or not getattr(get_messages(request), "used", False):
        drain_messages(request, patches)


def _shape_invalid(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: ActionOutcome,
    *,
    rotated: bool,
) -> HttpResponse:
    """Shape an invalid submission as a patch addressing only the failed form."""
    patches = Patches(request)
    form = outcome.form
    zone = _morph_turned_away(backend, request, outcome, patches)
    if form is not None:
        patches.set_form(form_meta(outcome.uid or "", form))
    _toast_messages(request, patches, zone)
    response = envelope_response(patches, request=request, rotated=rotated)
    response[RESPONSE_FORM] = "invalid"
    if outcome.uid:
        response[RESPONSE_ACTION] = outcome.uid
    return response


def _shape_running(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: ActionOutcome,
    *,
    rotated: bool,
) -> HttpResponse:
    """Shape a repeat whose first press still runs as a 409 to send again later.

    The form says why under the number it was posted with, and the header tells the send
    from one an action answered with a 409 of its own.
    """
    patches = Patches(request)
    zone = None
    if outcome.redirect_to is None:
        zone = _morph_turned_away(backend, request, outcome, patches)
    _toast_messages(request, patches, zone)
    response = envelope_response(patches, request=request, rotated=rotated)
    response.status_code = _CONFLICT
    response[RESPONSE_FORM] = FORM_RUNNING
    response["Retry-After"] = _RETRY_AFTER
    return response


def _morph_turned_away(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: ActionOutcome,
    patches: Patches,
) -> str | None:
    """Morph the form of a submission turned away, returning the zone that shows it.

    A named zone re-renders with the bound form, else `extract: true` trims it by uid.
    """
    form = outcome.form
    uid = outcome.uid or ""
    page_path = served_target(request, outcome.page_path)
    zone = form_zone(request, page_path)
    with _messages_watched(request):
        if zone is not None:
            overrides = zone_overrides(form, outcome.wizard, outcome.action_name)
            patches.morph(zone=zone, overrides=overrides)
        else:
            html = render_origin_page(
                backend,
                request,
                outcome.action_name,
                form,
                page_path,
                outcome.url_kwargs,
                uid=outcome.uid,
            )
            patches.morph_form(uid, html)
    return zone


def _shape_advance(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: ActionOutcome,
    *,
    rotated: bool,
) -> HttpResponse:
    """Shape a wizard step advance as a master-zone morph, never a redirect.

    The next step renders on the page serving the zones, and its denial redirects. No
    page load follows to show the pending messages, so they turn into toasts.
    """
    wizard = outcome.wizard
    redirect_to = outcome.redirect_to
    if redirect_to is None:
        response = HttpResponse(status=204)
        set_partial_vary(response)
        return response
    if wizard is None:
        return _step_redirect(redirect_to)
    step = resolve_url_to_match(redirect_to, request, filter_reserved=False)
    step_page = None if step is None else step.page_path
    # The step URL comes from the posted origin, so only the wizard's own page morphs.
    if step is None or step_page is None or step_page != outcome.page_path:
        return _step_redirect(redirect_to)
    page_path = served_page(request, step_page)
    if _step_denies(request, page_path, step):
        return _step_redirect(redirect_to)
    patches = Patches(request)
    with _messages_watched(request), admitted_visit(request, step.visit) as visit:
        zone = _render_step(
            backend, visit, outcome, patches, page_path, step.url_kwargs
        )
    if should_push_steps(wizard):
        patches.push_url(redirect_to)
    _toast_messages(request, patches, zone)
    return envelope_response(patches, request=request, rotated=rotated)


def _step_redirect(redirect_to: str) -> HttpResponse:
    """Return the plain step redirect a client without the runtime follows."""
    response = HttpResponseRedirect(redirect_to)
    set_partial_vary(response)
    return response


def _step_denies(
    request: "HttpRequest", page_path: "Path", step: "OriginMatch"
) -> bool:
    """Return True when the page of the next step refuses a visit of its URL.

    The step is stored by now, so the rule and the guards read no row the POST loaded.
    """
    outcome = page_manager.admits(
        page_path, request, step.url_kwargs, {}, visit=step.visit
    )
    return isinstance(outcome, PageRefusal)


def _render_step(
    backend: "FormActionBackend",
    visit: "HttpRequest",
    outcome: ActionOutcome,
    patches: Patches,
    page_path: "Path",
    url_kwargs: dict[str, object],
) -> str | None:
    """Render the next step on the `visit` of its URL and return the zone it morphs.

    The zone renders directly, as the step lives on another URL, its assets forwarded.
    A form without one is morphed alone.
    """
    wizard = type(cast("FormWizard", outcome.wizard))(
        request=visit, url_kwargs=url_kwargs
    )
    form = wizard.current_form()
    overrides = zone_overrides(form, wizard, outcome.action_name)
    zone = form_zone(visit, page_path)
    if zone is None:
        html = backend.render_invalid_page(
            visit,
            outcome.action_name,
            form,
            page_path,
            url_kwargs,
            overrides=overrides,
            uid=outcome.uid,
        )
        patches.morph_form(outcome.uid or "", html)
        return None
    result = render_zone(
        page_path, (zone,), visit, url_kwargs=url_kwargs, overrides=overrides
    )
    patches.morph({keys.ZONE: zone}, finished_zone(result.html[zone]))
    patches.absorb_zone_result(result)
    return zone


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

    A visit is a GET and drops the body, but it alone reaches another host or scheme.
    """
    if redirect.status_code not in _RESENT:
        return False
    (visit,) = redirected(request, redirect["Location"]).envelope().ops
    sent = visit.extras
    return "external" not in sent and not urlsplit(str(sent["href"])).scheme


def _shape_denied(
    request: "HttpRequest", outcome: ActionOutcome, *, rotated: bool
) -> HttpResponse:
    """Shape the redirect of a denied action as a visit marked `refused`.

    A validate pass gets no operation, as a check in the background moves no page.
    """
    if partial_intent(request).validate_fields:
        sent = envelope_response(Patches(request), request=request, rotated=rotated)
        return carried_redirect(sent, outcome.raw)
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
    return carried_redirect(sent, redirect)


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
    with _messages_watched(request):
        if zone is not None:
            patches.morph(zone=zone)
        else:
            html = render_origin_page(
                backend,
                request,
                outcome.action_name,
                None,
                page_path,
                url_kwargs,
                uid=outcome.uid,
            )
            patches.morph_form(uid, html)
    _toast_messages(request, patches, zone)
    return envelope_response(patches, request=request, rotated=rotated)
