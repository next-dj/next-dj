from __future__ import annotations

import re
from html import unescape
from typing import TYPE_CHECKING, Final


if TYPE_CHECKING:
    from collections.abc import Callable

    from django.http import HttpRequest, HttpResponse


type Answer = HttpResponse | str | None

DURING: Final[list[Callable[[], object]]] = []
"""What the next action calls while it runs, each one once."""

ANSWERS: Final[list[Answer | Exception]] = []
"""What the next action answers or raises in place of its redirect, each one once."""

EARLY: Final[list[Callable[[], object]]] = []
"""What `SessionFirst` calls once a POST has read its session, each one once."""

SESSION_FIRST: Final = f"{__name__}.SessionFirst"
"""The dotted path `MIDDLEWARE` names `SessionFirst` by."""

MESSAGES: Final = (
    '{% for message in messages %}<p class="message">{{ message }}</p>{% endfor %}'
)
"""The template source `message_texts` reads the flash messages of."""

_ERROR: Final = re.compile(r'class="errorlist[^"]*"[^>]*><li>([^<]*)<')
_MESSAGE: Final = re.compile(r'class="message">([^<]*)<')


class SessionFirst:
    """A middleware that reads the session of a POST ahead of its action."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Read the session, let another press overtake this one, then go on."""
        if request.method == "POST":
            request.session.keys()
            if EARLY:
                EARLY.pop(0)()
        return self.get_response(request)


def answered(otherwise: HttpResponse) -> Answer:
    """Run what the test queued for the action, then give its answer or `otherwise`."""
    while DURING:
        DURING.pop(0)()
    answer = ANSWERS.pop(0) if ANSWERS else otherwise
    if isinstance(answer, Exception):
        raise answer
    return answer


def forget_queued() -> None:
    """Drop what an earlier test queued and no action took."""
    for queued in (DURING, ANSWERS, EARLY):
        queued.clear()


def error_texts(html: str) -> list[str]:
    """Return the first error of every list the forms in `html` show."""
    return [unescape(text) for text in _ERROR.findall(html)]


def message_texts(html: str) -> list[str]:
    """Return the flash messages `MESSAGES` rendered into `html`."""
    return [unescape(text) for text in _MESSAGE.findall(html)]
