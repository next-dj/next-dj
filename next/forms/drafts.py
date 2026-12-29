"""Wizard drafts, the one codec every backend stores them by, and the bundled backends.

A draft keeps the posted data of each step another step follows, never the last one.
"""

import hashlib
import secrets
import time
import types
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, TypeGuard, override

from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import ImproperlyConfigured
from django.utils.crypto import salted_hmac

from next.conf.shapes import (
    EMPTY,
    Section,
    Shape,
    backend_options,
    count,
    enforce,
    pick,
    text,
)
from next.identity import session_key
from next.wire import CSRF_FIELD

from .leases import free_key, lease_value, leased, take_key


if TYPE_CHECKING:
    from django.contrib.sessions.backends.base import SessionBase
    from django.core.cache.backends.base import BaseCache
    from django.http import HttpRequest


type StepData = Mapping[str, tuple[str, ...]]
"""The posted values of one step, each field name with every value it carried."""


@dataclass(frozen=True, slots=True)
class WizardDraft:
    """The posted data of each saved step of one pass of a wizard, at one version.

    A page of the pass sends its id back, so `done` completes the pass it showed.
    """

    pass_id: str
    version: int = 0
    touched: float = 0.0
    steps: Mapping[str, StepData] = types.MappingProxyType({})

    @classmethod
    def fresh(cls) -> "WizardDraft":
        """Return the empty draft of a new pass."""
        return cls(pass_id=secrets.token_hex(16))

    def with_step(self, step: str, data: StepData) -> "WizardDraft":
        """Return the next version, `step` holding `data` after every other step."""
        steps = {name: held for name, held in self.steps.items() if name != step}
        steps[step] = types.MappingProxyType(dict(data))
        return type(self)(
            self.pass_id, self.version + 1, time.time(), types.MappingProxyType(steps)
        )

    def follows(self, stored: "WizardDraft | None") -> bool:
        """Whether this draft is the version right after `stored`, in the same pass."""
        if stored is None:
            return self.version == 1
        return stored.pass_id == self.pass_id and stored.version + 1 == self.version


_FRAMEWORK_PREFIX: Final = "_next_"


def posted_fields(request: "HttpRequest") -> StepData:
    """Return what a POST carries for its form, the CSRF and framework fields aside."""
    return {
        name: tuple(request.POST.getlist(name))
        for name in request.POST
        if name != CSRF_FIELD and not name.startswith(_FRAMEWORK_PREFIX)
    }


def posted_digest(salt: str, rows: Iterable[Iterable[str]]) -> str:
    """Return a keyed digest of `rows` of posted text, which never yields them back.

    Each text goes in behind its length, so no two sets of rows share one spelling.
    """
    pieces: list[bytes] = []
    for row in rows:
        for posted in row:
            raw = posted.encode("utf-8", "surrogatepass")
            pieces += (b"%d:" % len(raw), raw)
        pieces.append(b";")
    return salted_hmac(salt, b"".join(pieces), algorithm="sha256").hexdigest()


def encode_draft(draft: WizardDraft) -> dict[str, object]:
    """Return the JSON-safe form of `draft` every bundled backend stores."""
    return {
        "pass_id": draft.pass_id,
        "version": draft.version,
        "touched": draft.touched,
        "steps": {
            step: {name: list(values) for name, values in data.items()}
            for step, data in draft.steps.items()
        },
    }


def _mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    """Whether `value` is a mapping, a `dict` settled before the slower ABC check."""
    return isinstance(value, (dict, Mapping))


_text: Final = str.__instancecheck__
"""`isinstance(value, str)` as one call `map` runs without a Python frame per value."""


def _strings(value: object) -> TypeGuard[Sequence[str]]:
    """Whether `value` is a list or a tuple of strings."""
    return isinstance(value, (list, tuple)) and all(map(_text, value))


def _decode_step(raw: object) -> StepData | None:
    """Return the posted values of one stored step, `None` for a misfit."""
    if not _mapping(raw):
        return None
    fields: dict[str, tuple[str, ...]] = {}
    for name, values in raw.items():
        if not isinstance(name, str) or not _strings(values):
            return None
        fields[name] = tuple(values)
    return types.MappingProxyType(fields)


def decode_draft(raw: object) -> WizardDraft | None:
    """Return the draft `raw` encodes, `None` for what `encode_draft` never wrote."""
    if not _mapping(raw):
        return None
    pass_id, steps = raw.get("pass_id"), raw.get("steps")
    version, touched = raw.get("version"), raw.get("touched")
    if not isinstance(pass_id, str) or not _mapping(steps):
        return None
    if isinstance(version, bool) or not isinstance(version, int):
        return None
    if isinstance(touched, bool) or not isinstance(touched, int | float):
        return None
    decoded: dict[str, StepData] = {}
    for step, data in steps.items():
        held = _decode_step(data)
        if not isinstance(step, str) or held is None:
            return None
        decoded[step] = held
    return WizardDraft(
        pass_id=pass_id,
        version=version,
        touched=float(touched),
        steps=types.MappingProxyType(decoded),
    )


def _decode_table(raw: object) -> dict[str, WizardDraft]:
    """Return the drafts of one visitor by storage id, dropping any misfit entry."""
    if not _mapping(raw):
        return {}
    table: dict[str, WizardDraft] = {}
    for storage_id, entry in raw.items():
        draft = decode_draft(entry)
        if isinstance(storage_id, str) and draft is not None:
            table[storage_id] = draft
    return table


def _kept(
    table: dict[str, WizardDraft], *, max_age: int | None, cap: int
) -> dict[str, object]:
    """Return the encoded table without abandoned drafts and past `cap` drafts.

    A draft untouched for `max_age` seconds goes first, then the least recent ones.
    """
    live = table
    if max_age is not None:
        oldest = time.time() - max_age
        live = {sid: draft for sid, draft in table.items() if draft.touched >= oldest}
    recent = sorted(live.items(), key=lambda item: item[1].touched)[-cap:]
    return {sid: encode_draft(draft) for sid, draft in recent}


class FormWizardBackend(ABC):
    """Keeps the wizard drafts of a visitor between requests, keyed by storage id."""

    @abstractmethod
    def load(self, request: "HttpRequest", storage_id: str) -> WizardDraft | None:
        """Return the stored draft, `None` when the visitor holds none."""

    @abstractmethod
    def save(self, request: "HttpRequest", storage_id: str, draft: WizardDraft) -> bool:
        """Store `draft` when it follows the stored one, else answer False.

        False means another request moved the draft first, so no update is lost.
        """

    @abstractmethod
    def clear(self, request: "HttpRequest", storage_id: str, pass_id: str) -> None:
        """Drop the stored draft of `pass_id`, keeping one a later pass started."""


def usable_timeout(value: object) -> TypeGuard[int | None]:
    """Whether a `TIMEOUT` option is whole seconds from 0, or `None` for no expiry."""
    return value is None or (
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
    )


WIZARD_BACKEND_KEY: Final = "FORM_WIZARD_BACKEND"

WIZARD_OPTIONS: Final = f"NEXT_FRAMEWORK[{WIZARD_BACKEND_KEY!r}]['OPTIONS']"
"""Where a report names the `OPTIONS` of the wizard backend."""

_MAX_DRAFTS: Final = Shape(count(1), "an integer from 1")

SESSION_OPTIONS: Final = Section({"MAX_DRAFTS": _MAX_DRAFTS})
"""The `OPTIONS` of `SessionFormWizardBackend`, which its reader and its check share."""

CACHE_OPTIONS: Final = Section(
    {
        "CACHE_ALIAS": Shape(text, "a non-empty string"),
        "TIMEOUT": Shape(usable_timeout, "an integer from 0 or None"),
        "MAX_DRAFTS": _MAX_DRAFTS,
    }
)
"""The `OPTIONS` of `CacheFormWizardBackend`, which its reader and its check share."""

_DEFAULTS: Final[Mapping[str, object]] = types.MappingProxyType(
    {"CACHE_ALIAS": "default", "MAX_DRAFTS": 8}
)

_LOCK_SECONDS: Final = 10
"""How long a crashed writer may hold the draft table of a visitor in the cache."""

_DIGEST_BYTES: Final = 16
"""The size of the digest that stands for a session key, too long for a collision."""


def _no_sessions(backend: object) -> ImproperlyConfigured:
    """Return the refusal of a backend asked to store a draft without sessions."""
    return ImproperlyConfigured(
        f"{type(backend).__name__} requires Django sessions to key wizard drafts. "
        "Add django.contrib.sessions to INSTALLED_APPS and SessionMiddleware to "
        "MIDDLEWARE, or configure a custom backend in FORM_WIZARD_BACKEND."
    )


type Holding = Callable[[], bool]
"""Whether a write still holds the table to itself."""


class _DraftTable[Place](FormWizardBackend):
    """The drafts of one visitor as one table, capped and pruned on every write.

    Each call finds the place of the table once, then reads and writes there.
    """

    _section: Section = SESSION_OPTIONS

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Read the options of `config`, refusing a misfit."""
        self.options = backend_options(WIZARD_OPTIONS, config)
        enforce(WIZARD_OPTIONS, self.options, self._section)
        self.max_drafts: int = pick(self.options, "MAX_DRAFTS", count(1), _DEFAULTS)

    def _max_age(self) -> int | None:
        """Return how long an untouched draft is kept, `None` for no limit."""
        return settings.SESSION_COOKIE_AGE

    @abstractmethod
    def _place(self, request: "HttpRequest", *, create: bool = False) -> Place | None:
        """Return where the table of the visitor lies, `None` for one without a session.

        A write asks to `create` the session a new visitor does not have yet.
        """

    @abstractmethod
    def _read(self, place: Place, *, sure: bool) -> object:
        """Return the table at `place` as written, `None` for none.

        A caller that acts on an absent table asks to be `sure` that it is.
        """

    @abstractmethod
    def _write(self, place: Place, table: dict[str, object]) -> None:
        """Store the encoded table at `place`."""

    @contextmanager
    def _locked(self, place: Place) -> Iterator[Holding]:
        """Hold the table at `place` for one read and write."""
        yield lambda: True

    @override
    def load(self, request: "HttpRequest", storage_id: str) -> WizardDraft | None:
        """Return the stored draft of `storage_id`, decoding no other entry."""
        place = self._place(request)
        if place is None:
            return None
        table = self._read(place, sure=request.method == "POST")
        return decode_draft(table.get(storage_id)) if _mapping(table) else None

    @override
    def save(self, request: "HttpRequest", storage_id: str, draft: WizardDraft) -> bool:
        """Store `draft` over the version it follows, pruning the visitor's table.

        A write that ends past its lock may have met another one, so it answers False.
        """
        place = self._place(request, create=True)
        if place is None:
            raise _no_sessions(self)
        with self._locked(place) as holds:
            if not holds():
                return False
            table = _decode_table(self._read(place, sure=True))
            if not draft.follows(table.get(storage_id)) or not holds():
                return False
            table[storage_id] = draft
            self._write(
                place, _kept(table, max_age=self._max_age(), cap=self.max_drafts)
            )
            return holds()

    @override
    def clear(self, request: "HttpRequest", storage_id: str, pass_id: str) -> None:
        """Drop the draft of `pass_id`, left to expire when another write holds it."""
        place = self._place(request)
        if place is None:
            return
        table = self._read(place, sure=False)
        if not _mapping(table) or storage_id not in table:
            return
        with self._locked(place) as holds:
            drafts = _decode_table(self._read(place, sure=True))
            stored = drafts.get(storage_id)
            if stored is None or stored.pass_id != pass_id or not holds():
                return
            del drafts[storage_id]
            self._write(place, {sid: encode_draft(d) for sid, d in drafts.items()})


SESSION_DRAFTS_KEY: Final = "_next_wizard"
"""The session key holding the draft table of `SessionFormWizardBackend`."""


class SessionFormWizardBackend(_DraftTable["SessionBase"]):
    """Stores drafts in the request session.

    Concurrent requests of one visitor follow the last write of the session store.
    """

    @override
    def _place(
        self, request: "HttpRequest", *, create: bool = False
    ) -> "SessionBase | None":
        """Return the session, which Django creates as it stores the first write."""
        return getattr(request, "session", None)

    @override
    def _read(self, place: "SessionBase", *, sure: bool) -> object:
        return place.get(SESSION_DRAFTS_KEY)

    @override
    def _write(self, place: "SessionBase", table: dict[str, object]) -> None:
        place[SESSION_DRAFTS_KEY] = table


class CacheFormWizardBackend(_DraftTable[str]):
    """Stores drafts in the Django cache under the session key of the visitor.

    A write holds the table through `cache.add`, so two requests never lose an update.
    """

    _section = CACHE_OPTIONS

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Read `CACHE_ALIAS`, `TIMEOUT` and `MAX_DRAFTS` from `OPTIONS`."""
        super().__init__(config)
        self.cache_alias: str = pick(self.options, "CACHE_ALIAS", text, _DEFAULTS)
        self._timeout_option: tuple[int | None] | None = (
            (pick(self.options, "TIMEOUT", usable_timeout, EMPTY),)
            if "TIMEOUT" in self.options
            else None
        )

    @override
    def _max_age(self) -> int | None:
        held = self._timeout_option
        return settings.SESSION_COOKIE_AGE if held is None else held[0]

    def _cache(self) -> "BaseCache":
        return caches[self.cache_alias]

    @override
    def _place(self, request: "HttpRequest", *, create: bool = False) -> str | None:
        """Return the cache key of the visitor, which never shows the session key."""
        visitor = session_key(request)
        if visitor is None and create:
            session = getattr(request, "session", None)
            if session is not None:
                session.create()
                visitor = session_key(request)
        if visitor is None:
            return None
        digest = hashlib.blake2b(visitor.encode(), digest_size=_DIGEST_BYTES)
        return f"next.wizard.{digest.hexdigest()}"

    @override
    @contextmanager
    def _locked(self, place: str) -> Iterator[Holding]:
        """Hold the lock under a value of this write, so none frees that of another."""
        alias, key, value = self.cache_alias, f"{place}:lock", lease_value()
        held = take_key(alias, key, value, _LOCK_SECONDS) == value
        try:
            yield lambda: held and leased(value, _LOCK_SECONDS)
        finally:
            if held:
                free_key(alias, key, value, _LOCK_SECONDS)

    @override
    def _read(self, place: str, *, sure: bool) -> object:
        """Return the stored table, one to be `sure` of put there empty when absent.

        A client that hides a failure finds none either, and the visitor would be told
        that the answers are gone, or a save would drop the drafts of other wizards.
        """
        table = self._cache().get(place)
        if table is None and sure:
            return take_key(self.cache_alias, place, {}, _LOCK_SECONDS)
        return table

    @override
    def _write(self, place: str, table: dict[str, object]) -> None:
        self._cache().set(place, table, self._max_age())


__all__ = [
    "CACHE_OPTIONS",
    "SESSION_DRAFTS_KEY",
    "SESSION_OPTIONS",
    "WIZARD_BACKEND_KEY",
    "WIZARD_OPTIONS",
    "CacheFormWizardBackend",
    "FormWizardBackend",
    "SessionFormWizardBackend",
    "StepData",
    "WizardDraft",
    "decode_draft",
    "encode_draft",
    "posted_digest",
    "posted_fields",
    "usable_timeout",
]
