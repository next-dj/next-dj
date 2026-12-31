"""The subject a request proves, and the one seam over its session and its user."""

import copy
import hashlib
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, KeysView, Mapping
from datetime import datetime, timedelta
from functools import partial
from importlib import import_module
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Final,
    NamedTuple,
    SupportsIndex,
    cast,
    override,
)

from django.conf import settings
from django.contrib import auth
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore as DatabaseStore
from django.contrib.sessions.backends.signed_cookies import SessionStore as CookieStore
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.utils import timezone
from django.utils.crypto import salted_hmac

from next.requests import CSRF_HELD_META, held_next, next_of


if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.contrib.auth.models import AnonymousUser


_BOUND_LABEL: Final = b"next.bound.subject\x00"
_PROBE: Final = timedelta(seconds=1)


class LiveIdentity(NamedTuple):
    """The user a credential proves now and the seconds its session has left."""

    user: object
    seconds_left: int | None


class SubjectBinding(ABC):
    """Decide what a credential is bound to, and the subject a later request proves.

    `binds` false marks one tying nothing, `shared` the subjects many visitors prove.
    """

    needs_sessions: ClassVar[bool] = False
    binds: ClassVar[bool] = True
    shared: ClassVar[frozenset[str]] = frozenset()

    @abstractmethod
    def issue(self, request: HttpRequest) -> str:
        """Return the subject a credential issued for `request` binds, or raise."""

    @abstractmethod
    def bound(self, request: HttpRequest) -> str | None:
        """Return the subject `request` proves now, None when it proves none."""


class TicketBinding(SubjectBinding):
    """Decide what a ticket is bound to, how a handshake proves it and stays live.

    A credential is what the handshake cookies carry, a bearer no handler ever sees.
    """

    needs_sessions = True

    @abstractmethod
    @override
    def issue(self, request: HttpRequest) -> str:
        """Return the subject a ticket negotiated by `request` binds, or raise.

        `InvalidTicketError` answers the negotiation with `406 session_unavailable`.
        """

    def respond(self, request: HttpRequest, response: HttpResponseBase) -> None:
        """Set the cookies a negotiation reply carries, nothing by default.

        A custom view calls it on its reply, `issue` leaves the cookie on the request.
        """

    @abstractmethod
    def credential(self, cookies: Mapping[str, str]) -> str | None:
        """Return the credential the handshake cookies carry, None without one.

        It runs off the event loop, so it may read the session store.
        """

    @abstractmethod
    def subject(self, credential: str) -> str | None:
        """Return the subject a credential proves, None when it proves none.

        It runs on the event loop of a socket, so it must not block.
        """

    @abstractmethod
    def live(self, credential: str) -> LiveIdentity | None:
        """Return the credential's user and seconds left, or None once it is gone."""

    def live_session(self, session_key: str) -> LiveIdentity | None:
        """Return the user of an SSE request's session key, or None once it is gone."""
        return stored_session(session_key)

    @override
    def bound(self, request: HttpRequest) -> str | None:
        """Return the subject the cookies of `request` prove, as a handshake does."""
        credential = self.credential(request.COOKIES)
        return None if credential is None else self.subject(credential)


def subject_digest(subject: str, salt: str) -> str:
    """Return a keyed digest of `subject` under `salt`, which never yields it back."""
    return salted_hmac(salt, subject, algorithm="sha256").hexdigest()


def bound_salt(purpose: str, subject: str) -> str:
    """Return the signer salt of a credential bound to `subject`, `purpose` for none.

    The salt never leaves the server, so a plain hash survives a `SECRET_KEY` rotation.
    """
    if not subject:
        return purpose
    digest = hashlib.sha256(_BOUND_LABEL + subject.encode()).hexdigest()
    return f"{purpose}.{digest}"


def request_subject(request: HttpRequest, binding: SubjectBinding, salt: str) -> str:
    """Return the digest of the subject `request` proves to `binding`, empty for none.

    It stays stable across requests and never yields the subject back.
    """
    subject = binding.bound(request)
    return "" if subject is None else subject_digest(subject, salt)


def account_subject(auth_hash: str, user_id: str) -> str:
    """Return the subject of a signed-in account, the same for every backend."""
    return f"user:{auth_hash}:{user_id}"


def account_parts(credential: str | None) -> tuple[str, str, str] | None:
    """Split an account credential into its auth hash, backend and user id."""
    match None if credential is None else credential.split(":", 3):
        case ["user", auth_hash, backend, user_id]:
            return auth_hash, backend, user_id
        case _:
            return None


def session_account(session: SessionBase) -> str | None:
    """Return the signed-in credential a session holds, without loading the user."""
    user_id = session.get(SESSION_KEY)
    if user_id is None:
        return None
    auth_hash = session.get(HASH_SESSION_KEY, "")
    backend = session.get(BACKEND_SESSION_KEY, "")
    return f"user:{auth_hash}:{backend}:{user_id}"


class SessionView:
    """A delegate over a session store or another view that counts the reads through it.

    Given `refuse`, it calls that in place of a rotation and of an attribute write.
    """

    __slots__ = ("_accessed", "_refuse", "_store")

    _accessed: bool
    _refuse: Callable[[], None] | None
    _store: "SessionBase | SessionView"

    def __init__(
        self,
        store: "SessionBase | SessionView",
        refuse: Callable[[], None] | None = None,
        *,
        accessed: bool | None = None,
    ) -> None:
        """Front `store`, its reads so far counted unless `accessed` says otherwise."""
        object.__setattr__(self, "_store", store)
        object.__setattr__(self, "_refuse", refuse)
        object.__setattr__(
            self, "_accessed", store.accessed if accessed is None else accessed
        )

    @property
    def accessed(self) -> bool:
        """Whether the request read the session, as `SessionMiddleware` asks."""
        return self._accessed

    @accessed.setter
    def accessed(self, value: bool) -> None:
        object.__setattr__(self, "_accessed", value)

    @property
    def modified(self) -> bool:
        """Whether the store holds a write `SessionMiddleware` saves."""
        return self._store.modified

    @modified.setter
    def modified(self, value: bool) -> None:
        self._store.modified = value

    @property
    def session_key(self) -> str | None:
        """Return the store's key, read without loading it."""
        return self._store.session_key

    @property
    def store_class(self) -> type[SessionBase]:
        """Return the class of the store beneath every view, read without loading it."""
        store = self._store
        return store.store_class if isinstance(store, SessionView) else type(store)

    def is_empty(self) -> bool:
        """Whether the store has neither a key nor data, read without loading it."""
        return self._store.is_empty()

    def keys(self) -> KeysView[str]:
        """Count the read and return the store's keys."""
        object.__setattr__(self, "_accessed", True)
        return self._store.keys()

    def discard(self) -> None:
        """Swap the store for a fresh copy under its key, so no earlier write is saved.

        A view beneath keeps its refusal and discards its own store in turn.
        """
        store = self._store
        if isinstance(store, SessionView):
            store.discard()
        else:
            object.__setattr__(self, "_store", type(store)(store.session_key))

    def __getattr__(self, name: str) -> object:
        """Count the read and return the store's attribute."""
        if name in SessionView.__slots__:
            raise AttributeError(name)
        object.__setattr__(self, "_accessed", True)
        return getattr(self._store, name)

    @override
    def __setattr__(self, name: str, value: object) -> None:
        """Set an attribute of the store, or refuse when the view refuses writes."""
        if name in {"accessed", "modified"}:
            object.__setattr__(self, name, value)
        elif self._refuse is not None:
            self._refuse()
        else:
            setattr(self._store, name, value)

    def __contains__(self, key: str) -> bool:
        """Count the read and ask the store."""
        object.__setattr__(self, "_accessed", True)
        return key in self._store

    def __getitem__(self, key: str) -> object:
        """Count the read and return the store's value."""
        object.__setattr__(self, "_accessed", True)
        return self._store[key]

    def __setitem__(self, key: str, value: object) -> None:
        """Count the read and write the value to the store."""
        object.__setattr__(self, "_accessed", True)
        self._store[key] = value

    def __delitem__(self, key: str) -> None:
        """Count the read and delete the value from the store."""
        object.__setattr__(self, "_accessed", True)
        del self._store[key]

    def __bool__(self) -> bool:
        """Whether the store holds a session, as `SessionBase` answers it."""
        return bool(self._store)

    @override
    def __reduce_ex__(self, protocol: SupportsIndex) -> str | tuple[object, ...]:
        """Pickle and copy the store alone, since a refusal guards one request."""
        return copy.copy, (self._store,)

    def cycle_key(self) -> None:
        """Refuse the new key, or let the store make it when nothing refuses."""
        self._rotate(self._store.cycle_key)

    async def acycle_key(self) -> None:
        """Refuse the new key, or let the store make it when nothing refuses."""
        await self._arotate(self._store.acycle_key)

    def flush(self) -> None:
        """Refuse the flush, or let the store run it when nothing refuses."""
        self._rotate(self._store.flush)

    async def aflush(self) -> None:
        """Refuse the flush, or let the store run it when nothing refuses."""
        await self._arotate(self._store.aflush)

    def create(self) -> None:
        """Refuse a new session, or let the store make it when nothing refuses."""
        self._rotate(self._store.create)

    async def acreate(self) -> None:
        """Refuse a new session, or let the store make it when nothing refuses."""
        await self._arotate(self._store.acreate)

    def delete(self, session_key: str | None = None) -> None:
        """Refuse the deletion, or let the store run it when nothing refuses."""
        self._rotate(partial(self._store.delete, session_key))

    async def adelete(self, session_key: str | None = None) -> None:
        """Refuse the deletion, or let the store run it when nothing refuses."""
        await self._arotate(partial(self._store.adelete, session_key))

    def _rotate(self, action: Callable[[], None]) -> None:
        object.__setattr__(self, "_accessed", True)
        if self._refuse is None:
            action()
        else:
            self._refuse()

    async def _arotate(self, action: Callable[[], Awaitable[None]]) -> None:
        object.__setattr__(self, "_accessed", True)
        if self._refuse is None:
            await action()
        else:
            self._refuse()


type RequestSession = SessionBase | SessionView


def request_session(request: HttpRequest) -> RequestSession | None:
    """Return the request's session store or the view over it, None without one."""
    session = getattr(request, "session", None)
    return session if isinstance(session, SessionBase | SessionView) else None


def session_key(request: HttpRequest) -> str | None:
    """Return the key of the request's session, read without loading it."""
    key = getattr(getattr(request, "session", None), "session_key", None)
    return key if isinstance(key, str) and key else None


def in_cookie(session: object) -> bool:
    """Whether `session` lives in its own cookie, so no store knows that it ended."""
    kind = session.store_class if isinstance(session, SessionView) else type(session)
    return issubclass(kind, CookieStore)


def visitor_proofs(request: HttpRequest) -> tuple[str, ...]:
    """Return what tells the visitor of `request`, the strongest first, none if unknown.

    The CSRF secret comes last, as it still proves one who had no session before. The
    key of a signed cookie is the data it holds, so its user is read from there.
    """
    secret = request.META.get(CSRF_HELD_META)
    browser = () if secret is None else (f"csrf:{secret}",)
    key = session_key(request)
    if key is not None:
        session = request.session
        if not in_cookie(session):
            return (f"session:{key}", *browser)
        user_id = session.get(SESSION_KEY)
        if user_id is not None:
            return (f"user:{user_id}", *browser)
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return (f"user:{user.pk}", *browser)
    return browser


def view_session(
    request: HttpRequest,
    refuse: Callable[[], None] | None = None,
    *,
    accessed: bool | None = None,
) -> SessionView | None:
    """Put a view over the request's session in its place, None without a session.

    A view already there stays beneath the new one, so its refusal still holds.
    """
    session = request_session(request)
    if session is None:
        return None
    view = SessionView(session, refuse, accessed=accessed)
    request.session = cast("SessionBase", view)
    return view


def _ignore() -> None:
    """Refuse a write by dropping it."""


def hold_session(request: HttpRequest) -> SessionView | None:
    """Make the request's session drop a rotation, for a reply that sets no cookie.

    A lazy user loaded later reads the session through the view and leaves its key.
    """
    return view_session(request, _ignore)


def session_user(store: SessionBase) -> object:
    """Load a session's user the way Django's `get_user` does, without writing to it.

    A socket has no response to carry a rotated cookie, so rotation stays with HTTP.
    """
    snapshot = SessionBase()
    snapshot.update(dict(store.items()))
    request = HttpRequest()
    request.session = cast("SessionBase", SessionView(snapshot, _ignore))
    return auth.get_user(request)


async def _given(user: object) -> object:
    """Return a user already loaded, as `request.auser` does."""
    return user


def bind_user(request: HttpRequest, user: object) -> None:
    """Give `request.user` and `request.auser` one user, as the middleware pairs them.

    `request.auser` then awaits no second load of a user already loaded.
    """
    request.user = cast("AbstractBaseUser | AnonymousUser", user)
    request.auser = cast(
        "Callable[[], Awaitable[AbstractBaseUser | AnonymousUser]]",
        partial(_given, user),
    )


def _deadline(store: SessionBase) -> datetime | None:
    """Return the fixed expiry date a session carries, None for a sliding one.

    A fixed date reads the same whatever the last modification was.
    """
    now = timezone.now()
    fixed = store.get_expiry_date(modification=now)
    sliding = store.get_expiry_date(modification=now + _PROBE)
    return fixed if fixed == sliding else None


def _seconds_left(store: SessionBase, *, deadline: bool) -> int | None:
    """Return the seconds a loaded session has left, or None when the store cannot tell.

    A database row keeps the deadline of every session, a cache keeps it out of reach.
    The store names the row, as one that hashes its keys saves it under another name.
    """
    if deadline and isinstance(store, DatabaseStore):
        row = store.create_model_instance({})
        rows = store.get_model_class().objects.filter(pk=row.pk)
        stored = rows.values_list("expire_date", flat=True).first()
        return 0 if stored is None else store.get_expiry_age(expiry=stored)
    fixed = _deadline(store)
    return None if fixed is None else store.get_expiry_age(expiry=fixed)


def session_store_class() -> type[SessionBase]:
    """Return the `SessionStore` `SESSION_ENGINE` names, as `SessionMiddleware` does."""
    store: type[SessionBase] = import_module(settings.SESSION_ENGINE).SessionStore
    return store


def live_store(
    session_key: str, *, deadline: bool = True
) -> tuple[SessionBase, int | None] | None:
    """Return a stored session and its seconds left, or None once it is gone.

    A load that dropped the key or began a new session found none to read.
    """
    store = session_store_class()(session_key)
    store.keys()
    if store.session_key != session_key or store.modified:
        return None
    left = _seconds_left(store, deadline=deadline)
    if left is not None and left <= 0:
        return None
    return store, left


def mark_signing(*, request: HttpRequest, **kwargs: object) -> None:
    """Count a login or a logout on its request, as the signals of Django report it."""
    next_of(request).signings += 1


def signings(request: HttpRequest) -> int:
    """Return how often `request` signed in or signed out."""
    held = held_next(request)
    return 0 if held is None else held.signings


def session_ended(request: HttpRequest) -> bool:
    """Whether `request` came with the cookie of a session that ended before it."""
    held = held_next(request)
    return held is not None and held.session_ended


def hand_session(request: HttpRequest, started: str) -> None:
    """Give a repeat without a live session the one its first press `started`.

    What this request wrote stays, except where that session holds the same name. With
    none to give, the cookie of an ended session is left to the answer of that press.
    Neither concerns a view, whose reply sets no cookie, nor a session kept in its
    cookie, as no server can tell that it ended.
    """
    held = getattr(request, "session", None)
    if not isinstance(held, SessionBase) or in_cookie(held):
        return
    written = dict(held.items())
    if held.session_key is not None:
        return
    if started:
        store = type(held)(started)
        known = set(store.keys())
        if store.session_key == started:
            store.update({name: written[name] for name in written.keys() - known})
            store.modified = True
            request.session = store
            return
    if request.COOKIES.pop(settings.SESSION_COOKIE_NAME, None) is not None:
        next_of(request).session_ended = True


def session_alive(session_key: str) -> bool:
    """Whether a handshake would find the stored session live, without its user."""
    return live_store(session_key) is not None


def stored_session(session_key: str) -> LiveIdentity | None:
    """Return a stored session's user and seconds left, or None once it is gone."""
    live = live_store(session_key)
    if live is None:
        return None
    store, left = live
    return LiveIdentity(session_user(store), left)


__all__ = [
    "LiveIdentity",
    "RequestSession",
    "SessionView",
    "SubjectBinding",
    "TicketBinding",
    "account_parts",
    "account_subject",
    "bind_user",
    "bound_salt",
    "hand_session",
    "hold_session",
    "in_cookie",
    "live_store",
    "mark_signing",
    "request_session",
    "request_subject",
    "session_account",
    "session_alive",
    "session_ended",
    "session_key",
    "session_store_class",
    "session_user",
    "signings",
    "stored_session",
    "subject_digest",
    "view_session",
    "visitor_proofs",
]
