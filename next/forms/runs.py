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
    Section,
    Shape,
    backend_options,
    count,
    enforce,
    number,
    pick,
    text,
)
from next.csrf import token_deferred
from next.pages.responses import reused_render
from next.requests import next_of

from .errors import FormStoreError
from .uid import sent_form


if TYPE_CHECKING:
    from django.core.cache.backends.base import BaseCache
    from django.http import HttpRequest


logger = logging.getLogger(__name__)

NUMBER_FIELD_NAME: Final = "_next_form_number"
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
_TAKE_PAUSES: Final = (0.0, _FIRST_PAUSE, 2 * _FIRST_PAUSE)
"""The seconds ahead of each time a key is asked for, the first one at once."""

type Outcome = list[Any]
"""What a repeat is answered with, plain JSON for any store."""


class FormRefusal(enum.StrEnum):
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
    FormRefusal.CHANGED: gettext_lazy(
        "Your earlier answers have changed since this page was opened. "
        "Check them and submit again."
    ),
    FormRefusal.EXPIRED: gettext_lazy(
        "Your earlier answers are not stored. Start from the first step."
    ),
    FormRefusal.RUNNING: gettext_lazy(
        "This form is being submitted already. Wait a moment before you try again."
    ),
    FormRefusal.FINISHED: gettext_lazy(
        "This form has already been submitted. Submit it again only to send a new one."
    ),
    FormRefusal.UNSAVED: gettext_lazy(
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
    def refusal(self) -> FormRefusal:
        """Return how a visitor is told of the run."""
        return FormRefusal.FINISHED if self.finished else FormRefusal.RUNNING


class FormRunBackend(ABC):
    """Lets the number of a rendered form run its action once and keeps its end.

    One instance serves every thread. A wizard claims inside the transaction of its
    action, so a store in the same database confines its own errors to a savepoint, or
    the action of a claim that fails can no longer write.
    """

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Keep the `OPTIONS` of the settings entry."""
        self.options = backend_options(RUN_OPTIONS, config)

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


def take_key(alias: str, key: str, value: object, seconds: int) -> object:
    """Put `value` under a free `key` of the cache `alias` and return what it holds.

    A holder may free it between the two steps, and a replica may not have it yet, so a
    key that reads as free is asked for again after a pause. One that is neither free
    nor held to the end is a failure the client of the cache hides.
    """
    store = caches[alias]
    for pause in _TAKE_PAUSES:
        if pause:
            time.sleep(pause)
        if store.add(key, value, seconds):
            return value
        held = store.get(key)
        if held is not None:
            return held
    raise FormStoreError(alias)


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
        """Take `slot` until the lease ends, or return the record that holds it."""
        value = _claim_value()
        held = take_key(self.cache_alias, slot, value, self.lease)
        return value if held == value else _decoded(held) or RunRecord()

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
    """The run of one number or pass as one request holds it, by a value of its own.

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


def run_slot(scope: str, name: str) -> str:
    """Return the key of the run under `name`, a fixed length every store accepts.

    The number of a form and the id of a wizard pass are random, so the key needs no
    session and outlives a login. `scope` is the uid of the action or the storage id.
    """
    return _SLOT_PREFIX + hashlib.sha256(f"{scope}\n{name}".encode()).hexdigest()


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


def form_number(request: "HttpRequest") -> str | None:
    """Return the number of the rendered form a POST carries, `None` without one.

    It names one send of the form, so a handler may key an outside call by it. A number
    of another shape than the tag and the runtime write is a 400.
    """
    if NUMBER_FIELD_NAME not in request.POST:
        return None
    raw = request.POST.get(NUMBER_FIELD_NAME, "")
    if not raw:
        return None
    if _NUMBER.fullmatch(raw) is None:
        msg = f"{NUMBER_FIELD_NAME} must be 16 to 128 characters from [A-Za-z0-9-]."
        raise BadRequest(msg)
    return raw


class FormNumbers:
    """The numbers the forms of one response carry.

    One random start serves the whole response, so a page of many forms stays small.
    """

    __slots__ = ("_order", "_start")

    def __init__(self) -> None:
        """Start with no number drawn."""
        self._start = secrets.token_hex(16)
        self._order = itertools.count()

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


def shown_number(request: "HttpRequest", uid: str | None, key: str | None) -> str:
    """Return the number the form of `uid` under `key` shows, empty on a page kept.

    A page without its CSRF token is one text for every visitor, and a page with an age
    comes back from the browser cache. The runtime draws the number of each send there.
    """
    sent = sent_form(request)
    if sent is not None and sent.number is not None and sent.is_form(uid, key):
        return sent.number
    if token_deferred(request) or reused_render(request):
        return ""
    return _numbers(request).draw()


FRAMEWORK.attach(run_backend_manager.reset)


__all__ = [
    "NUMBER_FIELD_NAME",
    "RUN_BACKEND_KEY",
    "RUN_OPTIONS",
    "RUN_SECTION",
    "CacheFormRunBackend",
    "FormNumbers",
    "FormRefusal",
    "FormRunBackend",
    "Outcome",
    "RunClaim",
    "RunRecord",
    "claim_run",
    "form_number",
    "read_run",
    "run_backend_manager",
    "run_slot",
    "shown_number",
    "take_key",
    "wait_run",
]
