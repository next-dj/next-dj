"""Throttled recheck of session liveness and topic grants for a live stream.

Both transports share it, so a revoked session or topic closes SSE and WS alike.
"""

import asyncio
import enum
import math
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from functools import partial
from typing import NamedTuple, override

from next.caches import FORK, FRAMEWORK, BoundedCache, lock
from next.identity import LiveIdentity
from next.ports import current_clock

from .binding import ticket_binding
from .pool import worker_pool


type TopicAuthorizer = Callable[[object, str], bool]
type _Reload = Callable[[str], LiveIdentity | None]
type Live = tuple[object, float | None] | None
"""A session's user and the clock moment it expires, None once the session is gone."""

_LIVENESS_ENTRIES = 65_536


class Access(enum.Enum):
    """Outcome of one access recheck."""

    GRANTED = "granted"
    SESSION_REVOKED = "session_revoked"
    TOPIC_DENIED = "topic_denied"


class _Read(NamedTuple):
    """One load of a session's liveness, started at `at` and shared until it is stale.

    The deadline counts from `at`, so a session read late expires a little early.
    """

    answer: Future[LiveIdentity | None]
    at: float
    ttl: float


class Liveness:
    """A single-flight cache of session liveness, shared by every stream of a subject.

    A reconnect wave of one user's tabs costs one store read a heartbeat, not one each.
    """

    __slots__ = ("_lock", "_reads")

    def __init__(self) -> None:
        """Start empty."""
        self._lock = lock()
        self._reads: BoundedCache[tuple[type, str], _Read] = BoundedCache(
            _LIVENESS_ENTRIES, depends=(FORK,)
        )

    def load(self, read: "_Request") -> Live:
        """Return the liveness a request asks for, waiting here for a due read."""
        held = self._claim(read)
        return _live(held, held.answer.result())

    async def aload(self, read: "_Request") -> Live:
        """Return the liveness a request asks for, awaiting a due read off the loop.

        The shield keeps a cancelled caller from cancelling the read others share.
        """
        held = self._claim(read)
        return _live(held, await asyncio.shield(asyncio.wrap_future(held.answer)))

    def _claim(self, read: "_Request") -> _Read:
        """Return the read to wait on, starting one on the worker pool if none is fresh.

        A forced read still joins one in flight, which started after the caller asked.
        """
        now = current_clock().now()
        with self._lock:
            held = self._reads.get(read.key)
            if held is not None and (
                not held.answer.done()
                or (now < held.at + held.ttl and not read.force and _answered(held))
            ):
                return held
            answer = worker_pool.submit(read.reload, read.key[1])
            held = self._reads[read.key] = _Read(answer, now, read.ttl)
        answer.add_done_callback(partial(self._settled, read.key, held))
        return held

    def _settled(self, key: tuple[type, str], held: _Read, _done: object) -> None:
        """Drop a read that failed or was cancelled, so it holds no traceback.

        A caller woken before this callback runs starts a new read by itself.
        """
        if _answered(held):
            return
        with self._lock:
            if self._reads.get(key) is held:
                self._reads.pop(key)

    def clear(self) -> None:
        """Forget every read, so the next recheck reads the store again."""
        with self._lock:
            self._reads.clear()


def _answered(held: _Read) -> bool:
    """Whether the store answered a read that ended, neither failed nor cancelled."""
    return not held.answer.cancelled() and held.answer.exception() is None


def _live(held: _Read, live: LiveIdentity | None) -> Live:
    """Return a read's user and the clock moment its session expires."""
    if live is None:
        return None
    user, left = live
    return user, None if left is None else held.at + left


class _Request(NamedTuple):
    """What one recheck asks `Liveness` for, keyed by the check class and the key."""

    key: tuple[type, str]
    reload: _Reload
    ttl: float
    force: bool


liveness = Liveness()
"""The liveness reads of this process, one per subject and heartbeat."""
FRAMEWORK.attach(liveness.clear)


class AccessCheck:
    """Recheck one stream's session and topic grants at most once per interval.

    `liveness` shares the session reads, so a `reload` override reads the key alone.
    """

    def __init__(
        self,
        topics: Sequence[str],
        *,
        authorizer: TopicAuthorizer | None,
        session_key: str | None,
        user: object,
        interval: float,
        expires_at: float | None = None,
    ) -> None:
        """Remember the grant baseline and the clock the connection opened with."""
        self._now = current_clock().now
        self._topics = tuple(topics)
        self._authorizer = authorizer
        self._session_key = session_key
        self._user = user
        self._current = user
        self._interval = interval
        self._expires_at = expires_at
        self._due_at = -math.inf
        self._verdict = Access.GRANTED
        self._bound = False
        self._baseline: tuple[bool, object] | None = None
        self._rechecking = asyncio.Lock()

    @property
    def user(self) -> object:
        """Return the user the last granted recheck loaded, the baseline before one."""
        return self._current

    @property
    def verdict(self) -> Access:
        """Return the last verdict without rechecking, for a path that must not wait."""
        return self._verdict

    @property
    def due(self) -> bool:
        """Whether a recheck is due, at the interval or at the session's deadline."""
        return self._due()

    def due_in(self) -> float:
        """Return the seconds until the next recheck is due, zero once it is."""
        deadline = self._due_at
        if self._expires_at is not None:
            deadline = min(deadline, self._expires_at)
        return max(0.0, deadline - self._now())

    def bind(self) -> None:
        """Revoke once the session is gone, since a handshake already found it live."""
        self._bound = True

    def check(self) -> Access:
        """Recheck in the calling thread when the interval has elapsed."""
        if not self._due():
            return self._verdict
        key = self._session_key
        live = None if key is None else liveness.load(self._request(key))
        return self._record(self._judge(live))

    async def acheck(self) -> Access:
        """Recheck off the loop when the interval has elapsed.

        Concurrent callers share one evaluation, the later ones read its verdict.
        """
        if not self._due():
            return self._verdict
        if self._authorizer is None and self._session_key is None:
            return self._record(Access.GRANTED)
        async with self._rechecking:
            if not self._due():
                return self._verdict
            key = self._session_key
            live = None if key is None else await liveness.aload(self._request(key))
            if self._authorizer is None and self._baseline is not None:
                return self._record(self._judge(live))
            return self._record(await worker_pool.run(self._judge, live))

    def _request(self, key: str) -> _Request:
        """Ask for a fresh read when the session's own deadline made the check due."""
        deadline = self._expires_at
        force = deadline is not None and self._now() >= deadline
        return _Request((type(self), key), self.reload, self._interval, force)

    def _due(self) -> bool:
        """Whether to evaluate again, at the interval or at the session's deadline."""
        if self._verdict is not Access.GRANTED:
            return False
        now = self._now()
        deadline = self._expires_at
        return now >= self._due_at or (deadline is not None and now >= deadline)

    def _record(self, verdict: Access) -> Access:
        """Store the verdict and schedule the next evaluation."""
        self._verdict = verdict
        self._due_at = self._now() + self._interval
        return verdict

    def _judge(self, live: Live) -> Access:
        """Weigh a liveness read, then ask the authorizer about every topic.

        A dead session at open binds nothing for an anonymous visitor's stale cookie.
        """
        user = self._user
        signed_in, pk = self._identity()
        if self._session_key is not None:
            current = self._live_user(live, signed_in=signed_in, pk=pk)
            if current is not None:
                user = current
            elif self._bound or signed_in:
                return Access.SESSION_REVOKED
            else:
                self._session_key = None
                self._expires_at = None
        self._bound = True
        if self._authorizer is not None:
            for topic in self._topics:
                if self._authorizer(user, topic) is not True:
                    return Access.TOPIC_DENIED
        self._current = user
        return Access.GRANTED

    def _identity(self) -> tuple[bool, object]:
        """Return whether the baseline user signed in and its pk, read once.

        A lazy request user loads on this first read, so it runs on the worker pool.
        """
        if self._baseline is None:
            user = self._user
            signed_in = bool(getattr(user, "is_authenticated", False))
            self._baseline = (signed_in, getattr(user, "pk", None))
        return self._baseline

    def _live_user(self, live: Live, *, signed_in: bool, pk: object) -> object | None:
        """Return the session's current user, or None once it is gone or a user swapped.

        The deadline follows the store, so a session renewed over HTTP stays open.
        """
        if live is None:
            return None
        user, expires_at = live
        if signed_in and (
            not getattr(user, "is_authenticated", False)
            or pk != getattr(user, "pk", None)
        ):
            return None
        self._expires_at = expires_at
        return user

    def reload(self, key: str) -> LiveIdentity | None:
        """Return the live user of the session key, as the ticket binding reads it."""
        return ticket_binding().live_session(key)


class SocketAccessCheck(AccessCheck):
    """Recheck a socket, whose `session_key` is the handshake credential instead."""

    @override
    def reload(self, key: str) -> LiveIdentity | None:
        """Return the live user the credential proves, as the binding reads it."""
        return ticket_binding().live(key)


__all__ = [
    "Access",
    "AccessCheck",
    "Live",
    "Liveness",
    "SocketAccessCheck",
    "TopicAuthorizer",
    "liveness",
]
