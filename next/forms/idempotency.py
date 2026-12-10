"""The idempotency key of a form submission, so one run answers every resend of it.

A key is optional, as a page without the runtime posts none and runs as it always did.
"""

import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from django.core.cache import caches
from django.core.cache.backends.base import BaseCache
from django.core.exceptions import BadRequest
from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase

from next.caches import IdentityMemo
from next.conf.merge import FROZEN_DEFAULTS
from next.conf.settings import next_framework_settings
from next.conf.shapes import EMPTY, Section, Shape, count, enforce, pick, text
from next.pages.responses import never_store
from next.ports import pending_answer
from next.utils import meta_key


HEADER: Final = "X-Next-Idempotency-Key"
"""The request header carrying the key of one submission, the same on each resend."""

SCOPE: Final = "FORM_IDEMPOTENCY"

_COUNTED: Final = count(1)

SHAPE: Final = Section(
    {
        "CACHE_ALIAS": Shape(text, "the alias of a configured cache"),
        "TIMEOUT": Shape(_COUNTED, "a number of seconds from 1"),
        "RETRY_AFTER": Shape(_COUNTED, "a number of seconds from 1"),
    }
)
"""Every `FORM_IDEMPOTENCY` key with what it accepts."""

PENDING: Final = "pending"
"""The slot value while the first run of a key is under way."""

_KEY: Final = re.compile(r"[A-Za-z0-9-]{1,128}")
_HEADER_KEY: Final = meta_key(HEADER)
_SLOT_PREFIX: Final = "next.idempotency."
_CONFLICT: Final = 409
_MISDIRECTED: Final = 421
_SERVER_ERRORS: Final = 500
_KEPT: Final = frozenset({"content-type", "location"})
_WIRE_PREFIX: Final = "x-next-"
_CLAIMS: Final = 2
_FIELDS: Final = 3

type Outcome = tuple[int, bytes, tuple[tuple[str, str], ...]]


@dataclass(frozen=True, slots=True)
class IdempotencySettings:
    """The `FORM_IDEMPOTENCY` scope read once, each omitted key at its default."""

    cache_alias: str
    timeout: int
    retry_after: int


def read_settings(scope: Mapping[str, object]) -> IdempotencySettings:
    """Return the settings `scope` asks for, refusing a value outside its shape."""
    defaults: Mapping[str, Any] = FROZEN_DEFAULTS[SCOPE]
    enforce(f"NEXT_FRAMEWORK[{SCOPE!r}]", scope, SHAPE)
    return IdempotencySettings(
        cache_alias=pick(scope, "CACHE_ALIAS", text, defaults),
        timeout=pick(scope, "TIMEOUT", _COUNTED, defaults),
        retry_after=pick(scope, "RETRY_AFTER", _COUNTED, defaults),
    )


def _read() -> IdempotencySettings:
    held = next_framework_settings.FORM_IDEMPOTENCY
    return read_settings(held if isinstance(held, Mapping) else EMPTY)


_SETTINGS: Final[IdentityMemo[IdempotencySettings]] = IdentityMemo()


def idempotency_settings() -> IdempotencySettings:
    """Return the `FORM_IDEMPOTENCY` settings, read again once the mapping moves."""
    return _SETTINGS.get(next_framework_settings.FORM_IDEMPOTENCY, _read)


def submission_key(request: HttpRequest) -> str | None:
    """Return the key the submission carries, `None` without one.

    A key longer than 128 characters or outside `[A-Za-z0-9-]` is a 400.
    """
    key = request.META.get(_HEADER_KEY)
    if key is None:
        return None
    if _KEY.fullmatch(key) is None:
        msg = f"{HEADER} must be 1 to 128 characters from [A-Za-z0-9-]."
        raise BadRequest(msg)
    return str(key)


def _owner(request: HttpRequest) -> str | None:
    """Return the session key, else the user id, a key is held under, else `None`."""
    session_key = getattr(getattr(request, "session", None), "session_key", None)
    if isinstance(session_key, str):
        return f"s:{session_key}"
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return f"u:{user.pk}"
    return None


def _slot(owner: str, uid: str, key: str) -> str:
    """Return the cache key of one submission, a fixed length every backend accepts."""
    digest = hashlib.sha256(f"{owner}\n{uid}\n{key}".encode()).hexdigest()
    return _SLOT_PREFIX + digest


def _final(status: int) -> bool:
    """Whether an answer of `status` is an outcome a resend may be answered with.

    A server error and a misdirected tunnel answer leave the action to run again.
    """
    return status < _SERVER_ERRORS and status != _MISDIRECTED


def _outcome(response: HttpResponse) -> Outcome:
    """Return what a replay sends, the status, the body and the headers clients read."""
    headers = tuple(
        (name, value)
        for name, value in response.items()
        if name.lower() in _KEPT or name.lower().startswith(_WIRE_PREFIX)
    )
    return response.status_code, response.content, headers


def _replayed(outcome: Outcome) -> HttpResponse:
    """Return the response of a stored outcome, never stored by any cache."""
    status, content, headers = outcome
    response = HttpResponse(content, status=status)
    for name, value in headers:
        response[name] = value
    never_store(response)
    return response


def _pending(request: HttpRequest, retry_after: int) -> HttpResponseBase:
    """Return the 409 of a resend whose first run is still under way."""
    response = pending_answer(request)
    response.status_code = _CONFLICT
    response["Retry-After"] = str(retry_after)
    never_store(response)
    return response


def _stored(held: object) -> Outcome | None:
    """Return `held` as an outcome, `None` for the pending mark or anything else."""
    if (
        isinstance(held, tuple)
        and len(held) == _FIELDS
        and isinstance(held[0], int)
        and isinstance(held[1], bytes)
        and isinstance(held[2], tuple)
    ):
        return held
    return None


def run_once(
    request: HttpRequest, uid: str, run: Callable[[], HttpResponseBase]
) -> HttpResponseBase:
    """Run a keyed submission once and answer each resend of its key alike.

    The first claim runs and stores its outcome, a resend replays it, and one arriving
    while the first is still under way answers 409. Nothing replayed runs any effect.
    """
    key = submission_key(request)
    owner = None if key is None else _owner(request)
    if key is None or owner is None:
        return run()
    current = idempotency_settings()
    store = caches[current.cache_alias]
    slot = _slot(owner, uid, key)
    for _ in range(_CLAIMS):
        if store.add(slot, PENDING, current.timeout):
            return _claimed(store, slot, current.timeout, run)
        held = store.get(slot)
        if held is not None:
            outcome = _stored(held)
            if outcome is None:
                return _pending(request, current.retry_after)
            return _replayed(outcome)
    return _pending(request, current.retry_after)


def _claimed(
    store: BaseCache, slot: str, timeout: int, run: Callable[[], HttpResponseBase]
) -> HttpResponseBase:
    """Run the claimed submission, keeping a final outcome and freeing any other."""
    try:
        response = run()
    except BaseException:
        store.delete(slot)
        raise
    if isinstance(response, HttpResponse) and _final(response.status_code):
        store.set(slot, _outcome(response), timeout)
    else:
        store.delete(slot)
    return response


__all__ = [
    "HEADER",
    "PENDING",
    "SCOPE",
    "SHAPE",
    "IdempotencySettings",
    "idempotency_settings",
    "read_settings",
    "run_once",
    "submission_key",
]
