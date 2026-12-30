"""The form of an action shown again in place, and the messages its render meets.

Every outcome that keeps the page and the validate pass answer through it.
"""

from contextlib import contextmanager
from typing import TYPE_CHECKING

from django.contrib.messages import get_messages
from django.contrib.messages.storage.base import BaseStorage

from next.forms.rendering import bound_overrides, render_origin_page

from .targets import form_zone


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from django.http import HttpRequest

    from next.forms.backends import FormActionBackend
    from next.forms.dispatch.responses import ActionOutcome
    from next.partial.patches import Patches


_MESSAGE_VARIANTS: dict[str, str] = {
    "debug": "info",
    "info": "info",
    "success": "success",
    "warning": "warning",
    "error": "error",
}


def drain_messages(request: "HttpRequest", patches: "Patches") -> "Patches":
    """Drain pending contrib.messages into toast patches.

    Iterating `get_messages` marks them read, so a full navigation does not replay.
    """
    for message in get_messages(request):
        variant = _MESSAGE_VARIANTS.get(message.level_tag, "info")
        patches.toast(str(message), variant=variant)
    return patches


@contextmanager
def messages_watched(request: "HttpRequest", *, left: bool = False) -> "Iterator[None]":
    """Forget any earlier read of the messages, so `used` tells of the render inside.

    `toast_messages` settles them after it. Messages that are `left` stay for the next
    answer, whatever the render printed, and a render that raises restores the mark.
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
    finally:
        if left:
            storage.used = read


def toast_messages(
    request: "HttpRequest", patches: "Patches", zone: str | None
) -> None:
    """Toast the pending messages, unless the `zone` just rendered printed them.

    A page rendered for its form alone keeps nothing it printed around the form.
    """
    if zone is None or not getattr(get_messages(request), "used", False):
        drain_messages(request, patches)


def morph_form(
    backend: "FormActionBackend",
    request: "HttpRequest",
    outcome: "ActionOutcome",
    page_path: "Path | None",
    patches: "Patches",
    *,
    checking: bool = False,
) -> None:
    """Morph the form of `outcome` as its page shows it now, then toast the messages.

    A named zone re-renders with the bound form, else `extract: true` trims the page to
    the form by its uid. A `checking` pass sends no js-context and leaves the messages,
    as the runtime drops its answer once the visitor submits the form.
    """
    zone, form = form_zone(request, page_path), outcome.form
    patches.reading()
    with messages_watched(request, left=checking):
        if zone is not None:
            overrides = bound_overrides(
                request, outcome.action_name, form, outcome.wizard
            )
            patches.morph(zone=zone, overrides=overrides, context=not checking)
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
            patches.morph_form(outcome.uid or "", html)
    if not checking:
        toast_messages(request, patches, zone)


__all__ = ["drain_messages", "messages_watched", "morph_form", "toast_messages"]
