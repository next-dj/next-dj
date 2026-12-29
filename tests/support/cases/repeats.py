from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import Client, override_settings

from next.forms.runs import CacheFormRunBackend
from next.testing import override_next_settings
from tests.support.answers import DURING, EARLY, SESSION_FIRST


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager

    from django.http import HttpRequest, HttpResponse


COOKIE: Final = settings.SESSION_COOKIE_NAME
SESSIONS: Final = "django.contrib.sessions.backends"
SESSION_STORAGE: Final = "django.contrib.messages.storage.session.SessionStorage"

RUNNING: Final = ("during", "trailing")
"""The places of `WHENS` where a repeat is served while the first press runs."""

WHENS: Final = ("after", "overtaken", "waiting", *RUNNING)
"""Where the first press ends as its repeat is served, as `Presses.twice` names it."""

WAITED: Final[list[Callable[[], object]]] = []
"""What happens while the next press waits in `Overlapping`, each one once."""

BLOCKED: Final[list[bool]] = []
"""Whether `SignsOut` ends the session of the next request."""

OFFICE: Final = "office_sid"
"""The cookie `OfficeSessions` keeps its session under."""


class Overlapping(CacheFormRunBackend):
    """A backend under which the first press runs to its end while a repeat waits."""

    def wait(self, slot: str) -> None:
        """Run what the test queued, as a backend with a `WAIT` above zero."""
        if WAITED:
            WAITED.pop(0)()


class ReadsUser:
    """A middleware that asks for the user of every request, as a guard does."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Load the user ahead of the view."""
        assert request.user.is_authenticated in {True, False}
        return self.get_response(request)


class CountsVisits:
    """A middleware that notes every request in its session, as analytics does."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Count the visit ahead of the view."""
        request.session["visits"] = request.session.get("visits", 0) + 1
        return self.get_response(request)


class NotesAnswers:
    """A middleware that writes to the session once the view has answered."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Note the status after the view."""
        answer = self.get_response(request)
        request.session["status"] = answer.status_code
        return answer


class SignsIn:
    """A middleware that signs a visitor in ahead of the view, as a trusted proxy."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Sign in the one user of the test unless the session holds him."""
        if not request.user.is_authenticated:
            login(request, User.objects.get())
        return self.get_response(request)


class CyclesKey:
    """A middleware that gives the session of every request a new key."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Change the key ahead of the view, as Django does for a rotated secret."""
        request.session.cycle_key()
        return self.get_response(request)


class TakesBack:
    """A middleware that keeps a value in the session for the time of a request."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Write the value ahead of the view and remove it after."""
        request.session["started"] = 1
        answer = self.get_response(request)
        assert request.session.pop("started") == 1
        return answer


class SignsOut:
    """A middleware that ends the session of a visitor blocked since, told once."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Sign the visitor out ahead of the view."""
        if BLOCKED:
            BLOCKED.clear()
            logout(request)
        return self.get_response(request)


class OfficeSessions(SessionMiddleware):
    """The session middleware of a back office, with a cookie of its own."""

    def process_request(self, request: HttpRequest) -> None:
        """Open the session the cookie of the office names."""
        request.session = self.SessionStore(request.COOKIES.get(OFFICE))

    def process_response(
        self, request: HttpRequest, response: HttpResponse
    ) -> HttpResponse:
        """Save what was written and set the cookie of the office."""
        if request.session.modified and not request.session.is_empty():
            request.session.save()
            response.set_cookie(OFFICE, request.session.session_key)
        return response


_AHEAD: Final[Mapping[str, tuple[str, ...]]] = {
    "bare": (),
    "user": (f"{__name__}.ReadsUser",),
    "visits": (f"{__name__}.CountsVisits",),
    "notes": (f"{__name__}.NotesAnswers",),
    "every": (),
    "signs": (f"{__name__}.SignsIn",),
    "cycles": (f"{__name__}.CyclesKey",),
    "takes": (f"{__name__}.TakesBack",),
    "blocks": (f"{__name__}.SignsOut",),
}
IN_COOKIE: Final = "signed_cookies"

SURROUNDINGS: Final = (
    *((stack, "db") for stack in ("bare", "user", "visits", "notes", "every")),
    *((stack, "cache") for stack in ("user", "visits", "every")),
    *((stack, IN_COOKIE) for stack in ("bare", "user", "visits", "notes", "every")),
)
"""The middleware and the session engine around both presses.

`every` is no middleware, it saves the session of each answer.
"""

SPARED: Final = (
    *((stack, name) for stack in ("bare", "user", "every") for name in ("db", "cache")),
    *((stack, IN_COOKIE) for stack in ("bare", "user")),
)
"""The surroundings under which a repeat writes nothing to its session."""

SAVED: Final = tuple(
    (stack, engine, told, when)
    for stack, engine in SURROUNDINGS
    for told in (False, True)
    for when in ("after", "waiting", *RUNNING)
    if ((stack, engine) in SPARED and not told)
    or (engine != IN_COOKIE and when != "trailing")
    if when != "waiting" or stack not in {"user", "visits"}
)
"""The `SURROUNDINGS` under which the session of the first press outlives its repeat.

A repeat is `told` why by a message in its session. Left out are the races of any two
requests of one session, a session read ahead of the other press, one kept in the cookie
both of them set, and one a repeat starts while the first press runs.
"""


def around(
    stack: str, engine: str = "db", *, stored_messages: bool = False
) -> AbstractContextManager[None]:
    """Return the settings both presses run under."""
    storage = {"MESSAGE_STORAGE": SESSION_STORAGE} if stored_messages else {}
    return override_settings(
        MIDDLEWARE=[*settings.MIDDLEWARE, *_AHEAD[stack]],
        SESSION_ENGINE=f"{SESSIONS}.{engine}",
        SESSION_SAVE_EVERY_REQUEST=stack == "every",
        **storage,
    )


def in_the_office() -> AbstractContextManager[None]:
    """Return the settings of a site part whose sessions are its own."""
    stack = [
        f"{__name__}.OfficeSessions" if name.endswith(".SessionMiddleware") else name
        for name in settings.MIDDLEWARE
    ]
    return override_settings(MIDDLEWARE=[*stack, *_AHEAD["notes"]])


def cookies_of(client: Client) -> dict[str, str]:
    """Return what the jar of `client` holds."""
    return {name: morsel.value for name, morsel in client.cookies.items()}


@dataclass(slots=True)
class Presses:
    """Two presses that leave one browser with the same cookies.

    Each answer lands in `jar` as it ends, so `jar` is what the browser is left with.
    """

    held: dict[str, str]
    kind: type[Client] = Client
    jar: dict[str, str] = field(init=False)
    answers: list[HttpResponse] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        """Start with the cookies both presses carry."""
        self.jar = dict(self.held)

    def browser(self, cookies: Mapping[str, str]) -> Client:
        """Return a client with `cookies` in its jar."""
        client = self.kind()
        client.cookies.load(dict(cookies))
        return client

    def press(self, send: Callable[[Client], HttpResponse]) -> HttpResponse:
        """Send one press with the first cookies and keep those its answer sets."""
        return self.land(send(self.browser(self.held)))

    def land(self, answer: HttpResponse) -> HttpResponse:
        """Take `answer` into the browser, its cookies over those already there."""
        self.jar.update({name: held.value for name, held in answer.cookies.items()})
        self.answers.append(answer)
        return answer

    def twice(
        self,
        when: str,
        first: Callable[[Client], HttpResponse],
        again: Callable[[Client], HttpResponse],
    ) -> HttpResponse:
        """Press `first` and `again`, return the answer of the latter.

        `overtaken` has it read its session before the first press runs, `waiting` has
        it wait for that one, and `during` is served while the first one runs, as is
        `trailing`, whose answer reaches the browser last.
        """
        if when in RUNNING:
            told: list[HttpResponse] = []
            DURING.append(lambda: told.append(again(self.browser(self.held))))
            answer = first(self.browser(self.held))
            landed = [*told, answer] if when == "during" else [answer, *told]
            for one in landed:
                self.land(one)
            return told[0]
        queue = {"overtaken": EARLY, "waiting": WAITED}.get(when)
        if queue is None:
            self.press(first)
        else:
            queue.append(lambda: self.press(first))
        reads = [SESSION_FIRST] if when == "overtaken" else []
        entry = {"BACKEND": f"{__name__}.Overlapping", "OPTIONS": {}}
        with (
            override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, *reads]),
            override_next_settings(FORM_RUN_BACKEND=entry),
        ):
            self.press(again)
        assert not queue
        return self.answers[-1]

    @property
    def session(self) -> dict[str, object]:
        """Return what the session of the browser holds once both are answered."""
        return dict(self.browser(self.jar).session.items())
