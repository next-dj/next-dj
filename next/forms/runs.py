"""The numbers of rendered forms and the backend that lets each one run once.

A number is claimed as its form is posted and finished once the action is durable.
"""

import enum
import hashlib
import itertools
import logging
import re
import secrets
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import TracebackType
from typing import TYPE_CHECKING, Any, Final, override

from django.core.cache import caches
from django.core.exceptions import BadRequest, ImproperlyConfigured, ValidationError
from django.utils.translation import gettext_lazy

from next.backends import SingleBackendManager
from next.caches import FRAMEWORK
from next.conf.merge import FROZEN_DEFAULTS
from next.conf.shapes import (
    EMPTY,
    Section,
    Shape,
    count,
    enforce,
    number,
    pick,
    require,
    text,
)
from next.csrf import token_deferred
from next.pages.responses import reused_render
from next.requests import held_next, next_of

from .drafts import usable_options


if TYPE_CHECKING:
    from django.core.cache.backends.base import BaseCache
    from django.http import HttpRequest


logger = logging.getLogger(__name__)

RUN_FIELD_NAME: Final = "_next_form_run"
"""The hidden field with the number of one form, empty on a page some cache keeps."""

RUN_BACKEND_KEY: Final = "FORM_RUN_BACKEND"

RUN_OPTIONS: Final = f"NEXT_FRAMEWORK[{RUN_BACKEND_KEY!r}]['OPTIONS']"
"""Where a report names the `OPTIONS` of the run backend."""

_SLOT_PREFIX: Final = "next.form.run."
_NUMBER: Final = re.compile(r"[A-Za-z0-9-]{16,128}")
_SECONDS: Final = count(1)
_WAIT: Final = number(positive=False)
_FIRST_PAUSE: Final = 0.05
_LONGEST_PAUSE: Final = 0.5

type Outcome = list[Any]
"""What a repeat is answered with, plain JSON for any store."""


class RunState(enum.StrEnum):
    """Why a submission is turned away, the `code` of the error the visitor reads."""

    CHANGED = "changed"
    EXPIRED = "expired"
    RUNNING = "running"
    FINISHED = "finished"
    UNSAVED = "unsaved"

    def error(self) -> ValidationError:
        """Return the error that tells the visitor what happened and what to do."""
        return ValidationError(str(_TEXTS[self]), code=self.value)


_TEXTS: Final = {
    RunState.CHANGED: gettext_lazy(
        "Your earlier answers have changed since this page was opened. "
        "Check them and submit again."
    ),
    RunState.EXPIRED: gettext_lazy(
        "Your earlier answers are not stored. Start from the first step."
    ),
    RunState.RUNNING: gettext_lazy(
        "This form is being submitted already. Wait a moment before you try again."
    ),
    RunState.FINISHED: gettext_lazy(
        "This form has already been submitted. Submit it again only to send a new one."
    ),
    RunState.UNSAVED: gettext_lazy(
        "Your answers could not be saved. Submit them again."
    ),
}


@dataclass(frozen=True, slots=True)
class RunRecord:
    """What a store holds for a claimed number, under way until it is `finished`.

    `owner` and `content` are keyed digests of who posted the form and what it held. The
    `outcome` answers a repeat, `None` for an answer nothing gives twice, and `session`
    is the key of a session the action started, empty for none.
    """

    finished: bool = False
    owner: str = ""
    content: str = ""
    outcome: Outcome | None = None
    session: str = field(default="", repr=False)

    @property
    def state(self) -> RunState:
        """Return how a visitor is told of the run."""
        return RunState.FINISHED if self.finished else RunState.RUNNING


class FormRunBackend(ABC):
    """Lets the number of a rendered form run its action once and keeps its end.

    One instance serves every thread. A wizard claims inside the transaction of its
    action, so a store in the same database confines its own errors to a savepoint, or
    the action of a claim that fails can no longer write.
    """

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Keep the `OPTIONS` of the settings entry."""
        raw = (config or EMPTY).get("OPTIONS", EMPTY)
        self.options = require(RUN_OPTIONS, raw, usable_options, "a dict")

    @abstractmethod
    def claim(self, slot: str) -> str | RunRecord:
        """Take a free `slot` and return the value of the claim, or the record in it.

        One atomic step, as two requests ask at once. No other claim has the value, and
        each ends by itself, as a killed process frees none. A run under way reads as
        `RunRecord()`, and a slot is 78 ASCII characters.
        """

    @abstractmethod
    def read(self, slot: str) -> RunRecord | None:
        """Return the record that holds `slot`, `None` for a free or an expired one."""

    @abstractmethod
    def finish(
        self, slot: str, value: str, record: RunRecord, at_least: int = 0
    ) -> None:
        """Keep `record` for the time of the backend, or `at_least` seconds if longer.

        It may come twice for one `value`, the later record in place of the first, and
        for a free slot nobody claimed, which takes it. A claim another request took
        since the one of `value` ran out stays as it is.
        """

    @abstractmethod
    def release(self, slot: str, value: str) -> None:
        """Free `slot` while the claim of `value` holds it, and only then."""

    def wait(self, slot: str) -> None:
        """Let a run that holds `slot` end before the slot is claimed, or do not wait.

        No transaction is open yet, and the slot may as well be free.
        """
        return

    def replays(self, request: "HttpRequest", *, same: bool) -> bool:
        """Whether a repeat gets the first answer, `same` when it posts what that did.

        Only the visitor who posted first is asked about, any other is refused before.
        """
        return same

    def unavailable(self, error: Exception) -> None:
        """Hear that the store failed before the action ran, which then runs unguarded.

        An override that raises refuses the submission instead.
        """
        logger.error(
            "The store of the form runs failed, so a repeat may run its action again",
            exc_info=error,
        )


RUN_SECTION: Final = Section(
    {
        "CACHE_ALIAS": Shape(text, "the alias of a configured cache"),
        "TIMEOUT": Shape(_SECONDS, "a number of seconds from 1"),
        "LEASE": Shape(_SECONDS, "a number of seconds from 1"),
        "WAIT": Shape(_WAIT, "a number of seconds from 0"),
    }
)
"""The `OPTIONS` of `CacheFormRunBackend`, which its reader and its check share."""

_DEFAULTS: Final[Mapping[str, Any]] = FROZEN_DEFAULTS[RUN_BACKEND_KEY]["OPTIONS"]


def _encoded(record: RunRecord) -> dict[str, object]:
    """Return the JSON-safe form a cache keeps of a finished run."""
    return {
        "owner": record.owner,
        "content": record.content,
        "outcome": record.outcome,
        "session": record.session,
    }


def _decoded(held: object) -> RunRecord | None:
    """Return the record a cache holds, any value but a finished run under way."""
    match held:
        case None:
            return None
        case {
            "owner": str(owner),
            "content": str(content),
            "outcome": list() | None as outcome,
            "session": str(session),
        }:
            return RunRecord(
                finished=True,
                owner=owner,
                content=content,
                outcome=outcome,
                session=session,
            )
        case _:
            return RunRecord()


def _claim_value() -> str:
    """Return a value no other claim holds, with the time it was made in front."""
    return f"{time.time():.3f}.{secrets.token_hex(16)}"


def _age(value: str) -> float:
    """Return the seconds since `value` was made for its claim."""
    return time.time() - float(value.rpartition(".")[0])


class CacheFormRunBackend(FormRunBackend):
    """Keeps the claims and the answers in the Django cache."""

    @override
    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Read `CACHE_ALIAS`, `TIMEOUT`, `LEASE` and `WAIT` from `OPTIONS`."""
        super().__init__(config)
        options = self.options
        enforce(RUN_OPTIONS, options, RUN_SECTION)
        self.cache_alias: str = pick(options, "CACHE_ALIAS", text, _DEFAULTS)
        self.timeout: int = pick(options, "TIMEOUT", _SECONDS, _DEFAULTS)
        self.lease: int = pick(options, "LEASE", _SECONDS, _DEFAULTS)
        self.wait_seconds: float = pick(options, "WAIT", _WAIT, _DEFAULTS)

    def _cache(self) -> "BaseCache":
        return caches[self.cache_alias]

    def _leased(self, value: str) -> bool:
        """Whether the claim of `value` still holds, so nothing else took its slot."""
        return _age(value) < self.lease

    @override
    def claim(self, slot: str) -> str | RunRecord:
        """Take `slot` until the lease ends, or return the record that holds it.

        A holder that frees it between the two steps leaves it taken for this request.
        """
        value = _claim_value()
        if self._cache().add(slot, value, self.lease):
            return value
        return self.read(slot) or RunRecord()

    @override
    def read(self, slot: str) -> RunRecord | None:
        return _decoded(self._cache().get(slot))

    @override
    def finish(
        self, slot: str, value: str, record: RunRecord, at_least: int = 0
    ) -> None:
        """Keep `record`, reading the slot first only once the lease is over."""
        store = self._cache()
        kept = _encoded(record)
        seconds = max(self.timeout, at_least)
        held = value if self._leased(value) else store.get(slot)
        if held is None:
            store.add(slot, kept, seconds)
        elif held == value:
            store.set(slot, kept, seconds)

    @override
    def release(self, slot: str, value: str) -> None:
        """Free `slot`, reading it first only once the lease is over."""
        store = self._cache()
        if self._leased(value) or store.get(slot) == value:
            store.delete(slot)

    @override
    def wait(self, slot: str) -> None:
        """Look at `slot` after growing pauses that add up to `WAIT` seconds."""
        left, pause = self.wait_seconds, _FIRST_PAUSE
        while left > 0:
            record = self.read(slot)
            if record is None or record.finished:
                return
            time.sleep(min(pause, left))
            left -= pause
            pause = min(pause * 2, _LONGEST_PAUSE)


# The settings key carries its own default path, so no fallback here.
run_backend_manager: Final = SingleBackendManager(RUN_BACKEND_KEY, base=FormRunBackend)


class _Outage:
    """Hand the failure of a store to its backend, which raises to refuse.

    A cache that is configured wrong is no outage, so its error is left to raise.
    """

    __slots__ = ("_backend",)

    def __init__(self, backend: FormRunBackend) -> None:
        """Hold the backend whose store the block asks."""
        self._backend = backend

    def __enter__(self) -> None:
        """Enter the block, which asks the store."""

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> bool:
        """Pass over a failure the backend takes, the block answering nothing."""
        if not isinstance(error, Exception) or isinstance(error, ImproperlyConfigured):
            return False
        self._backend.unavailable(error)
        return True


@dataclass(frozen=True, slots=True)
class RunClaim:
    """The run of one number as one request holds it, under a value of its own.

    The action has run or come undone by then, so a store that fails changes no answer.
    """

    backend: FormRunBackend
    slot: str
    value: str

    def finish(self, record: RunRecord, at_least: int = 0) -> None:
        """Keep the end of the run, so no repeat runs it again."""
        try:
            self.backend.finish(self.slot, self.value, record, at_least)
        except Exception:
            logger.exception("The end of a form run was not kept")

    def release(self) -> None:
        """Free a run that did not land, so the next press may claim it."""
        try:
            self.backend.release(self.slot, self.value)
        except Exception:
            logger.exception("A form run that did not land was not freed")


def run_slot(scope: str, run: str) -> str:
    """Return the key of one run, a fixed length every store accepts.

    A run is a random number, so its key needs no session and outlives a login.
    """
    return _SLOT_PREFIX + hashlib.sha256(f"{scope}\n{run}".encode()).hexdigest()


def claim_run(slot: str) -> RunClaim | RunRecord | None:
    """Claim `slot`, or return the record that holds it, `None` to run unguarded."""
    backend = run_backend_manager.get()
    with _Outage(backend):
        held = backend.claim(slot)
        return RunClaim(backend, slot, held) if isinstance(held, str) else held
    return None


def read_run(slot: str) -> RunRecord | None:
    """Return the record that holds `slot`, `None` for a free one or a failed store."""
    backend = run_backend_manager.get()
    with _Outage(backend):
        return backend.read(slot)
    return None


def wait_run(slot: str) -> None:
    """Let the run that holds `slot` end, as long as the backend waits for it."""
    backend = run_backend_manager.get()
    with _Outage(backend):
        backend.wait(slot)


def form_run(request: "HttpRequest") -> str | None:
    """Return the number of the rendered form a POST carries, `None` without one.

    It names one send of the form, so a handler may key an outside call by it. A number
    of another shape than the tag and the runtime write is a 400.
    """
    if RUN_FIELD_NAME not in request.POST:
        return None
    raw = request.POST.get(RUN_FIELD_NAME, "")
    if not raw:
        return None
    if _NUMBER.fullmatch(raw) is None:
        msg = f"{RUN_FIELD_NAME} must be 16 to 128 characters from [A-Za-z0-9-]."
        raise BadRequest(msg)
    return raw


class FormNumbers:
    """The numbers the forms of one response carry, and the one a repeat shows again.

    One random start serves the whole response, so a page of many forms stays small.
    """

    __slots__ = ("_order", "_start", "kept")

    def __init__(self) -> None:
        """Start with no number drawn and none to show again."""
        self._start = secrets.token_hex(16)
        self._order = itertools.count()
        self.kept: tuple[str, str] | None = None

    def draw(self) -> str:
        """Return the next number, the random start alone for the first form."""
        order = next(self._order)
        return f"{self._start}-{order}" if order else self._start


def _numbers(request: "HttpRequest") -> FormNumbers:
    """Return the numbers of the response to `request`, creating them."""
    namespace = next_of(request)
    numbers = namespace.form_numbers
    if numbers is None:
        numbers = namespace.form_numbers = FormNumbers()
    return numbers


def shown_number(request: "HttpRequest", uid: str | None) -> str:
    """Return the number a form of the action `uid` shows, empty on a page shown twice.

    A page without its CSRF token is one text for every visitor, and a page with an age
    comes back from the browser cache. The runtime draws the number of each send there.
    """
    held = held_next(request)
    numbers = None if held is None else held.form_numbers
    if numbers is not None and numbers.kept is not None and numbers.kept[0] == uid:
        return numbers.kept[1]
    if token_deferred(request) or reused_render(request):
        return ""
    return _numbers(request).draw()


def keep_number(request: "HttpRequest", uid: str, run: str) -> None:
    """Have the forms of `uid` this response shows carry the number of the POST again.

    A new one would let the next press run an action whose first press is under way.
    """
    _numbers(request).kept = (uid, run)


FRAMEWORK.attach(run_backend_manager.reset)


__all__ = [
    "RUN_BACKEND_KEY",
    "RUN_FIELD_NAME",
    "RUN_OPTIONS",
    "RUN_SECTION",
    "CacheFormRunBackend",
    "FormNumbers",
    "FormRunBackend",
    "Outcome",
    "RunClaim",
    "RunRecord",
    "RunState",
    "claim_run",
    "form_run",
    "keep_number",
    "read_run",
    "run_backend_manager",
    "run_slot",
    "shown_number",
    "wait_run",
]
