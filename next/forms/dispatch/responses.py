"""Outcome types and response coercion for the form action dispatch pipeline."""

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, cast

from django.contrib import messages
from django.core.exceptions import BadRequest
from django.db.models import Model
from django.http import HttpResponse, HttpResponseBase, HttpResponseRedirect

from next.forms.origin import resolve_origin
from next.introspect import callable_name, code_filename
from next.pages import page
from next.pages.responses import frame_page_response


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import Protocol

    from django import forms as django_forms
    from django.http import HttpRequest

    from next.forms.backends import FormActionBackend
    from next.forms.wizard import FormWizard

    class _SuccessMessageSource(Protocol):
        """A form or wizard exposing a get_success_message hook."""

        def get_success_message(self, cleaned_data: dict[str, Any]) -> str | None: ...


_HTTP_ERROR_FLOOR = 400

MISSING_ORIGIN: Final = "Missing or invalid _next_form_origin"
"""The 400 of an action POST whose origin is absent or resolves to no route."""

NO_ORIGIN_PAGE: Final = "The _next_form_origin names no page to re-render"
"""The 400 of a re-render whose posted origin resolves to a route with no page."""


class ActionOutcomeKind(StrEnum):
    """Discriminator for the pipeline outcomes a backend shapes into responses."""

    RESULT = "result"
    INVALID = "invalid"
    WIZARD_ADVANCE = "wizard_advance"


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


def _send_success_message(
    request: "HttpRequest", source: object, cleaned_data: dict[str, Any]
) -> None:
    """Flash the declared success message through django.contrib.messages."""
    if not hasattr(source, "get_success_message"):
        return
    message = cast("_SuccessMessageSource", source).get_success_message(cleaned_data)
    if message:
        messages.success(request, message)


def _flash_success_before_rerender(
    request: "HttpRequest",
    source: object,
    cleaned_data: dict[str, Any],
    raw: HttpResponseBase | str | None,
    page_path: "Path | None",
) -> bool:
    """Flash the success message ahead of an in-place origin re-render."""
    # A None result re-renders at once, so the message must reach the store first.
    if raw is None and page_path is not None:
        _send_success_message(request, source, cleaned_data)
        return True
    return False


def _handler_label(handler: "Callable[..., object] | str") -> str:
    """Return how a refused return names its handler, with the file it lives in."""
    if isinstance(handler, str):
        return handler
    name = getattr(handler, "__qualname__", None) or callable_name(handler)
    filename = code_filename(handler)
    label = f"form action handler {name}"
    return label if filename is None else f"{label} ({filename})"


def _normalize_handler_response(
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


def _origin_rerender_response(
    backend: "FormActionBackend",
    request: "HttpRequest",
    action_name: str,
    uid: str | None,
) -> HttpResponse:
    """Re-render the origin page after a valid submission's handler returned None.

    The response skips `backend.shape_response`, so INVALID envelopes stay untouched.
    """
    origin_match = resolve_origin(request)
    if origin_match is None:
        raise BadRequest(MISSING_ORIGIN)
    if origin_match.page_path is None:
        raise BadRequest(NO_ORIGIN_PAGE)
    html = backend.render_invalid_page(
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
    response = _normalize_handler_response(response, handler)

    if response is None:
        if request and action_name and backend:
            return _origin_rerender_response(backend, request, action_name, uid)
        return HttpResponse(status=204)
    if isinstance(response, HttpResponseBase):
        return response
    return HttpResponse(response)


__all__ = ["ActionOutcome", "ActionOutcomeKind", "ensure_http_response"]
