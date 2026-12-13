"""Wizard drafts, the one codec every backend stores them by, and the bundled backends.

A draft keeps the posted data of each step another step follows, never the last one.
"""

import secrets
import time
import types
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, TypeGuard, cast, override

from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import ImproperlyConfigured

from next.conf.shapes import EMPTY, Section, Shape, count, enforce, pick, require, text


if TYPE_CHECKING:
    from django.core.cache.backends.base import BaseCache
    from django.http import HttpRequest


type StepData = Mapping[str, tuple[str, ...]]
"""The posted values of one step, each field name with every value it carried."""


@dataclass(frozen=True, slots=True)
class WizardDraft:
    """The posted data of each saved step of one run of a wizard, at one version.

    The run token names the run, so its completion is claimed once per version.
    """

    run: str
    version: int = 0
    touched: float = 0.0
    steps: Mapping[str, StepData] = types.MappingProxyType({})

    @classmethod
    def fresh(cls) -> "WizardDraft":
        """Return the empty draft of a new run."""
        return cls(run=secrets.token_hex(16))

    def with_step(self, step: str, data: StepData) -> "WizardDraft":
        """Return the next version, `step` holding `data` after every other step."""
        steps = {name: held for name, held in self.steps.items() if name != step}
        steps[step] = types.MappingProxyType(dict(data))
        return type(self)(
            self.run, self.version + 1, time.time(), types.MappingProxyType(steps)
        )

    def follows(self, stored: "WizardDraft | None") -> bool:
        """Whether this draft is the version right after `stored`, in the same run."""
        if stored is None:
            return self.version == 1
        return stored.run == self.run and stored.version + 1 == self.version


_CSRF_FIELD: Final = "csrfmiddlewaretoken"
_FRAMEWORK_PREFIX: Final = "_next_"


def step_payload(request: "HttpRequest") -> StepData:
    """Return what a step POST carries for its form, the framework fields left out."""
    return {
        name: tuple(request.POST.getlist(name))
        for name in request.POST
        if name != _CSRF_FIELD and not name.startswith(_FRAMEWORK_PREFIX)
    }


def encode_draft(draft: WizardDraft) -> dict[str, object]:
    """Return the JSON-safe form of `draft` every bundled backend stores."""
    return {
        "run": draft.run,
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
    run, steps = raw.get("run"), raw.get("steps")
    version, touched = raw.get("version"), raw.get("touched")
    if not isinstance(run, str) or not _mapping(steps):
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
        run=run,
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


def _session_key(request: "HttpRequest", *, create: bool) -> str:
    """Return the request session key, optionally creating a session for it."""
    session = getattr(request, "session", None)
    if session is None:
        return ""
    if session.session_key is None:
        if not create:
            return ""
        session.create()
    return cast("str", session.session_key)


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
    def claim(
        self, request: "HttpRequest", storage_id: str, draft: WizardDraft
    ) -> bool:
        """Take the completion of the run of `draft` at its version, once in all."""

    @abstractmethod
    def release(
        self, request: "HttpRequest", storage_id: str, draft: WizardDraft
    ) -> None:
        """Give back the claim `claim` took on `draft`, so a retry of its version wins.

        A claim that rolls back with the action transaction has nothing to give back.
        """

    @abstractmethod
    def clear(self, request: "HttpRequest", storage_id: str, run: str) -> None:
        """Drop the stored draft of `run`, keeping one a later run started."""


def usable_options(value: object) -> TypeGuard[Mapping[str, object]]:
    """Whether a wizard backend `OPTIONS` value is a mapping."""
    return isinstance(value, Mapping)


def usable_timeout(value: object) -> TypeGuard[int | None]:
    """Whether a `TIMEOUT` option is whole seconds from 0, or `None` for no expiry."""
    return value is None or (
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
    )


WIZARD_OPTIONS: Final = "NEXT_FRAMEWORK['FORM_WIZARD_BACKEND']['OPTIONS']"
"""Where a report names the `OPTIONS` of the wizard backend."""

_ALIAS: Final = Shape(text, "a non-empty string")
_MAX_DRAFTS: Final = Shape(count(1), "an integer from 1")

SESSION_OPTIONS: Final = Section({"CACHE_ALIAS": _ALIAS, "MAX_DRAFTS": _MAX_DRAFTS})
"""The `OPTIONS` of `SessionFormWizardBackend`, which its reader and its check share."""

CACHE_OPTIONS: Final = Section(
    {
        "CACHE_ALIAS": _ALIAS,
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


def _no_sessions(backend: object) -> ImproperlyConfigured:
    """Return the refusal of a backend asked to store a draft without sessions."""
    return ImproperlyConfigured(
        f"{type(backend).__name__} requires Django sessions to key wizard drafts. "
        "Add django.contrib.sessions to INSTALLED_APPS and SessionMiddleware to "
        "MIDDLEWARE, or configure a custom backend in FORM_WIZARD_BACKEND."
    )


class _DraftTable(FormWizardBackend):
    """The drafts of one visitor as one table, capped and pruned on every write.

    A completion is claimed through `cache.add`, the one atomic step a cache offers.
    """

    _section: Section = SESSION_OPTIONS

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Read the options of `config`, refusing a misfit."""
        raw = (config or EMPTY).get("OPTIONS", EMPTY)
        options = require(WIZARD_OPTIONS, raw, usable_options, "a dict")
        enforce(WIZARD_OPTIONS, options, self._section)
        self.cache_alias: str = pick(options, "CACHE_ALIAS", text, _DEFAULTS)
        self.max_drafts: int = pick(options, "MAX_DRAFTS", count(1), _DEFAULTS)

    def _cache(self) -> "BaseCache":
        return caches[self.cache_alias]

    def _max_age(self) -> int | None:
        """Return how long an untouched draft is kept, `None` for no limit."""
        return settings.SESSION_COOKIE_AGE

    @abstractmethod
    def _read(self, request: "HttpRequest") -> object:
        """Return the stored table of the visitor as written, `None` for none."""

    @abstractmethod
    def _write(self, request: "HttpRequest", table: dict[str, object]) -> None:
        """Store the encoded table of the visitor."""

    @contextmanager
    def _locked(self, request: "HttpRequest") -> Iterator[bool]:
        """Hold the table of the visitor for one read and write, True when held."""
        del request
        yield True

    @override
    def load(self, request: "HttpRequest", storage_id: str) -> WizardDraft | None:
        """Return the stored draft of `storage_id`, decoding no other entry."""
        table = self._read(request)
        return decode_draft(table.get(storage_id)) if _mapping(table) else None

    @override
    def save(self, request: "HttpRequest", storage_id: str, draft: WizardDraft) -> bool:
        """Store `draft` over the version it follows, pruning the visitor's table."""
        with self._locked(request) as held:
            if not held:
                return False
            table = _decode_table(self._read(request))
            if not draft.follows(table.get(storage_id)):
                return False
            table[storage_id] = draft
            self._write(
                request, _kept(table, max_age=self._max_age(), cap=self.max_drafts)
            )
            return True

    @override
    def claim(
        self, request: "HttpRequest", storage_id: str, draft: WizardDraft
    ) -> bool:
        """Add the claim key of the run at its version, which only one caller adds."""
        key = self._claim_key(request, storage_id, draft)
        return bool(self._cache().add(key, value=True, timeout=self._max_age()))

    @override
    def release(
        self, request: "HttpRequest", storage_id: str, draft: WizardDraft
    ) -> None:
        """Delete the claim key of the run at its version."""
        self._cache().delete(self._claim_key(request, storage_id, draft))

    def _claim_key(
        self, request: "HttpRequest", storage_id: str, draft: WizardDraft
    ) -> str:
        """Return the cache key that claims the run of `draft` at its version."""
        session_key = _session_key(request, create=True)
        if not session_key:
            raise _no_sessions(self)
        run = f"{draft.run}:{draft.version}"
        return f"next_wizard:claim:{session_key}:{storage_id}:{run}"

    @override
    def clear(self, request: "HttpRequest", storage_id: str, run: str) -> None:
        """Drop the draft of `run`, leaving it to expire when another write holds it."""
        stored = self.load(request, storage_id)
        if stored is None or stored.run != run:
            return
        with self._locked(request) as held:
            table = _decode_table(self._read(request))
            stored = table.get(storage_id)
            if not held or stored is None or stored.run != run:
                return
            del table[storage_id]
            self._write(request, {sid: encode_draft(d) for sid, d in table.items()})


SESSION_DRAFTS_KEY: Final = "_next_wizard"
"""The session key holding the draft table of `SessionFormWizardBackend`."""


class SessionFormWizardBackend(_DraftTable):
    """Stores drafts in the request session, claiming completions in the cache.

    Concurrent requests of one visitor follow the last write of the session store.
    """

    @override
    def _read(self, request: "HttpRequest") -> object:
        session = getattr(request, "session", None)
        return None if session is None else session.get(SESSION_DRAFTS_KEY)

    @override
    def _write(self, request: "HttpRequest", table: dict[str, object]) -> None:
        session = getattr(request, "session", None)
        if session is None:
            raise _no_sessions(self)
        session[SESSION_DRAFTS_KEY] = table


class CacheFormWizardBackend(_DraftTable):
    """Stores drafts in the Django cache under the session key of the visitor.

    A write holds the table through `cache.add`, so two requests never lose an update.
    """

    _section = CACHE_OPTIONS

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Read `CACHE_ALIAS`, `TIMEOUT` and `MAX_DRAFTS` from `OPTIONS`."""
        super().__init__(config)
        options = cast("Mapping[str, object]", (config or EMPTY).get("OPTIONS", EMPTY))
        self._timeout_option: tuple[int | None] | None = (
            (pick(options, "TIMEOUT", usable_timeout, EMPTY),)
            if "TIMEOUT" in options
            else None
        )

    @override
    def _max_age(self) -> int | None:
        held = self._timeout_option
        return settings.SESSION_COOKIE_AGE if held is None else held[0]

    def _key(self, request: "HttpRequest", *, create: bool) -> str:
        session_key = _session_key(request, create=create)
        if not session_key and create:
            raise _no_sessions(self)
        return f"next_wizard:{session_key}" if session_key else ""

    @override
    @contextmanager
    def _locked(self, request: "HttpRequest") -> Iterator[bool]:
        key = f"{self._key(request, create=True)}:lock"
        cache = self._cache()
        held = bool(cache.add(key, value=True, timeout=_LOCK_SECONDS))
        try:
            yield held
        finally:
            if held:
                cache.delete(key)

    @override
    def _read(self, request: "HttpRequest") -> object:
        key = self._key(request, create=False)
        return self._cache().get(key) if key else None

    @override
    def _write(self, request: "HttpRequest", table: dict[str, object]) -> None:
        self._cache().set(self._key(request, create=True), table, self._max_age())


__all__ = [
    "CACHE_OPTIONS",
    "SESSION_DRAFTS_KEY",
    "SESSION_OPTIONS",
    "WIZARD_OPTIONS",
    "CacheFormWizardBackend",
    "FormWizardBackend",
    "SessionFormWizardBackend",
    "StepData",
    "WizardDraft",
    "decode_draft",
    "encode_draft",
    "step_payload",
    "usable_options",
    "usable_timeout",
]
