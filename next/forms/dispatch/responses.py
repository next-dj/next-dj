"""Outcome types and response coercion for the form action dispatch pipeline."""

from dataclasses import dataclass
from enum import StrEnum
from itertools import chain
from typing import TYPE_CHECKING, Any, Final

from django.contrib import messages
from django.core.exceptions import BadRequest, PermissionDenied, ValidationError
from django.db.models import Model
from django.forms import BaseFormSet
from django.http import HttpResponse, HttpResponseBase, HttpResponseRedirect

from next.forms.origin import form_origin
from next.forms.rendering import render_origin_page
from next.forms.runs import FormRefusal
from next.introspect import callable_name, code_filename
from next.pages import page
from next.pages.responses import frame_page_response


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import Protocol

    from django import forms as django_forms
    from django.forms import BaseForm
    from django.http import HttpRequest

    from next.forms.backends import FormActionBackend
    from next.forms.wizard import FormWizard

    from . import DispatchState

    class SuccessMessageSource(Protocol):
        """A form, a formset or a wizard exposing a get_success_message hook."""

        cleaned_data: object

        def get_success_message(self, cleaned_data: object) -> str | None:
            """Return the message, worded from a dict or the list a formset cleans."""


HTTP_ERROR_FLOOR = 400

MISSING_ORIGIN: Final = "Missing or invalid _next_form_origin"
"""The 400 of an action POST whose origin is absent, or answers its visitor a 404."""

NO_ORIGIN_PAGE: Final = "The _next_form_origin names no page to re-render"
"""The 400 of a re-render whose posted origin resolves to a route with no page."""


class ActionOutcomeKind(StrEnum):
    """Discriminator for the pipeline outcomes a backend shapes into responses."""

    RESULT = "result"
    INVALID = "invalid"
    WIZARD_ADVANCE = "wizard_advance"
    DENIED = "denied"
    """A redirect in place of an action that never ran or did not run to its end."""
    RUNNING = "running"
    """A repeat whose first press still runs, its form back under the same number."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ActionOutcome:
    """One pipeline decision waiting to be shaped into an HTTP response.

    Fields may be added in future versions, construct with keywords only.
    """

    kind: ActionOutcomeKind
    action_name: str
    uid: str | None = None
    raw: Any = None
    form: "django_forms.Form | None" = None
    redirect_to: str | None = None
    url_kwargs: dict[str, object] | None = None
    wizard: "FormWizard | None" = None
    page_path: "Path | None" = None
    origin: str | None = None
    replayed: bool = False
    """Whether it repeats the answer of an action that ran for an earlier press."""


class RefusalError(Exception):
    """A valid submission the action refuses, from its own body or the run of its form.

    It leaves the action block, so the transaction rolls back before the form answers.
    """

    def __init__(
        self,
        form: "BaseForm | BaseFormSet[BaseForm] | None",
        error: ValidationError,
        wizard: "FormWizard | None" = None,
        redirect_to: str | None = None,
    ) -> None:
        """Hold the bound form the errors land on, or the step URL to go to instead."""
        super().__init__(error)
        self.form = form
        self.error = error
        self.wizard = wizard
        self.redirect_to = redirect_to


class RunRefusalError(RefusalError):
    """A repeat turned away by the run of its form, `running` while that is not over."""

    def __init__(
        self,
        reason: FormRefusal,
        form: "BaseForm | BaseFormSet[BaseForm] | None" = None,
        wizard: "FormWizard | None" = None,
        redirect_to: str | None = None,
    ) -> None:
        """Hold the words of `reason` for the form, or for the step to go to instead."""
        super().__init__(form, reason.error(), wizard, redirect_to)
        self.running = reason is FormRefusal.RUNNING


def called(
    call: "Callable[..., object]", resolved: dict[str, Any], state: "DispatchState"
) -> object:
    """Call `call` with `resolved`, a `PermissionDenied` from its body on record."""
    try:
        return call(**resolved)
    except PermissionDenied:
        state.deny("handler", "raised")
        raise


def refusable(
    call: "Callable[..., object]",
    resolved: dict[str, Any],
    state: "DispatchState",
    form: "BaseForm | BaseFormSet[BaseForm]",
    wizard: "FormWizard | None" = None,
) -> object:
    """Call `call` with `resolved`, a `ValidationError` from its body refusing `form`.

    Only the call itself is guarded, so its dependencies still fail as they raise.
    """
    try:
        return called(call, resolved, state)
    except ValidationError as error:
        raise RefusalError(form, error, wizard) from error


def lay_error(form: "BaseForm | BaseFormSet[BaseForm]", error: ValidationError) -> None:
    """Add `error` to the bound `form`, a key it has no field for as a non-field error.

    A formset takes every message among its non-form errors.
    """
    laid = error.update_error_dict({})
    if isinstance(form, BaseFormSet):
        form.non_form_errors().extend(chain.from_iterable(laid.values()))
        return
    for name, errors in laid.items():
        form.add_error(name if name in form.fields else None, errors)


def send_success_message(
    request: "HttpRequest", source: "SuccessMessageSource", cleaned_data: object
) -> None:
    """Flash the declared success message through django.contrib.messages."""
    message = source.get_success_message(cleaned_data)
    if message:
        messages.success(request, message)


def _handler_label(handler: "Callable[..., object] | str") -> str:
    """Return how a refused return names its handler, with the file it lives in."""
    if isinstance(handler, str):
        return handler
    name = getattr(handler, "__qualname__", None) or callable_name(handler)
    filename = code_filename(handler)
    label = f"form action handler {name}"
    return label if filename is None else f"{label} ({filename})"


def normalize_handler_response(
    raw: object, handler: "Callable[..., object] | str"
) -> HttpResponseBase | str | None:
    """Coerce handler output to a response, a string or `None`, refusing any other."""
    if raw is None or isinstance(raw, (HttpResponseBase, str)):
        return raw
    if isinstance(raw, Model):
        get_absolute_url = getattr(raw, "get_absolute_url", None)
        if get_absolute_url is not None:
            # Mirrors Django's CreateView convention for a returned instance.
            return HttpResponseRedirect(str(get_absolute_url()))
    msg = (
        f"{_handler_label(handler)} returned {type(raw).__name__}, return an "
        "HttpResponseBase such as HttpResponse, StreamingHttpResponse or "
        "FileResponse, a str, None, or a model instance with get_absolute_url()."
    )
    raise TypeError(msg)


def refused_origin(request: "HttpRequest") -> BadRequest:
    """Return the 400 of an origin that is no page the visitor of `request` may see.

    The session counts as read, so `Vary` never tells a page whose guard asks the user.
    """
    session = getattr(request, "session", None)
    if session is not None:
        session.accessed = True
    return BadRequest(MISSING_ORIGIN)


def _origin_rerender_response(
    backend: "FormActionBackend",
    request: "HttpRequest",
    action_name: str,
    uid: str | None,
) -> HttpResponse:
    """Re-render the origin page after a valid submission's handler returned None.

    The response skips `backend.shape_response`, so INVALID envelopes stay untouched.
    """
    origin_match = form_origin(request)
    if origin_match is None:
        raise refused_origin(request)
    if origin_match.page_path is None:
        raise BadRequest(NO_ORIGIN_PAGE)
    html = render_origin_page(
        backend,
        request,
        action_name,
        None,
        origin_match.page_path,
        dict(origin_match.url_kwargs),
        uid=uid,
    )
    response = HttpResponse(html)
    frame_page_response(page, origin_match.page_path, request, response)
    return response


def ensure_http_response(
    response: HttpResponseBase | str | None,
    request: "HttpRequest | None" = None,
    action_name: str | None = None,
    backend: "FormActionBackend | None" = None,
    uid: str | None = None,
) -> HttpResponseBase:
    """Coerce `None` or a `str` into an `HttpResponse`, passing any response as is."""
    handler = (
        "a form action handler"
        if action_name is None
        else f"the handler of action {action_name!r}"
    )
    response = normalize_handler_response(response, handler)

    if response is None:
        if request and action_name and backend:
            return _origin_rerender_response(backend, request, action_name, uid)
        return HttpResponse(status=204)
    if isinstance(response, HttpResponseBase):
        return response
    return HttpResponse(response)


__all__ = ["ActionOutcome", "ActionOutcomeKind", "ensure_http_response"]
