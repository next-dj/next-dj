"""Throttled recheck of session liveness and topic grants for a live stream.

Both transports share it, so a revoked session or topic closes SSE and WS alike.
"""

import asyncio
import enum
import logging
import math
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from functools import partial
from typing import Final, NamedTuple, override

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import DatabaseError, InterfaceError
from django.http import Http404
from django.utils.functional import LazyObject

from next.caches import FORK, FRAMEWORK, BoundedCache, lock
from next.connections import return_connections
from next.diagnostics import FailureLog
from next.identity import LiveIdentity
from next.ports import current_clock

from .binding import ticket_binding
from .deadlines import within
from .lifecycle import UnansweredError
from .pool import CALL_PATIENCE, worker_pool


logger = logging.getLogger(__name__)
_failures = FailureLog(logger)

type TopicAuthorizer = Callable[[object, str], bool]
type _Reload = Callable[[str], LiveIdentity | None]
type Live = tuple[object, float | None] | None
"""A session's user and the clock moment it expires, None once the session is gone."""

_LIVENESS_ENTRIES = 65_536

_DENIALS: Final = (PermissionDenied, PermissionError, Http404, ObjectDoesNotExist)
"""What an authorizer raises to refuse, read before a silence as one is an `OSError`."""

_SILENCE: Final = (DatabaseError, InterfaceError, OSError)
"""What a database, a network or a deadline raises, a `TimeoutError` as an `OSError`."""

_UNANSWERED: Final = "No store answered an access recheck that no earlier grant covers."
_STANDS: Final = (
    "An access recheck of a realtime stream got no answer, so its last grant stands "
    "for one more interval."
)


class Access(enum.Enum):
    """Outcome of one access recheck, `UNKNOWN` while the last grant outlives a silence.

    `refused` tells that the stream ends, kept on the member as each message reads it.
    """

    GRANTED = "granted"
    SESSION_REVOKED = "session_revoked"
    TOPIC_DENIED = "topic_denied"
    UNKNOWN = "unknown"

    refused: bool

    def __init__(self, outcome: str) -> None:
        """Note whether `outcome` ends the stream."""
        self.refused = outcome not in {"granted", "unknown"}


def allows(authorizer: TopicAuthorizer, user: object, topics: Sequence[str]) -> bool:
    """Whether the authorizer answers `True` for every topic, raising no refusal."""
    try:
        return all(authorizer(user, topic) is True for topic in topics)
    except _DENIALS:
        return False


def _patience(interval: float) -> float:
    """Return the seconds a recheck waits for an answer, its interval unless short."""
    return max(interval, CALL_PATIENCE)


@contextmanager
def _reading() -> Generator[None]:
    """Read any failure of a session store as its silence, as each raises its own."""
    try:
        yield
    except Exception as error:
        raise UnansweredError(_UNANSWERED) from error


class _Read(NamedTuple):
    """One load of a session's liveness, started at `at` and shared until it is stale.

    The deadline counts from `at`, so a session read late expires a little early.
    """

    answer: Future[LiveIdentity | None]
    at: float
    ttl: float

    def joined(self, now: float, *, force: bool) -> bool:
        """Whether a caller shares this read, a running one within its patience alone.

        A forced caller joins a running one too, which started after the caller asked.
        """
        if self.answer.done():
            return now < self.at + self.ttl and not force and _answered(self)
        return now < self.at + _patience(self.ttl)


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
        """Return the liveness a request asks for, waiting here for a due read.

        A store silent for that long raises `TimeoutError`, the read kept for others.
        """
        held = self._claim(read)
        if not held.answer.done():
            clock = current_clock()
            clock.wait(held.answer, clock.now() + _patience(read.ttl))
        return _live(held, held.answer.result(0))

    async def aload(self, read: "_Request") -> Live:
        """Return the liveness a request asks for, awaiting a due read off the loop.

        The shield keeps a cancelled caller from cancelling the read others share.
        """
        held = self._claim(read)
        return _live(held, await asyncio.shield(asyncio.wrap_future(held.answer)))

    def _claim(self, read: "_Request") -> _Read:
        """Return the read to wait on, starting one on the worker pool for none."""
        now = current_clock().now()
        with self._lock:
            held = self._reads.get(read.key)
            if held is not None and held.joined(now, force=read.force):
                return held
            answer = worker_pool.submit(_loaded, read)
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


def _loaded(read: "_Request") -> LiveIdentity | None:
    """Return what the store holds, a lazy user loaded here and never on the loop."""
    live = read.reload(read.key[1])
    if live is not None:
        _identity(live[0])
    return live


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


class _Identity(NamedTuple):
    """Who a stream was opened for, whether signed in and under which pk."""

    signed_in: bool
    pk: object


class _Judged(NamedTuple):
    """What a recheck found, its verdict and what the stream keeps for the next one."""

    verdict: Access
    user: object
    baseline: _Identity
    session_key: str | None


def _identity(user: object) -> _Identity:
    """Return the identity of a user, which a lazy request user loads for."""
    signed_in = bool(getattr(user, "is_authenticated", False))
    return _Identity(signed_in, getattr(user, "pk", None))


def _same(user: object, baseline: _Identity) -> bool:
    """Whether the session's current user is still the one a signed-in stream had."""
    return not baseline.signed_in or _identity(user) == baseline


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
        self._baseline: _Identity | None = None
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
        """Recheck in the calling thread when the interval has elapsed.

        The thread gives its connections back after that, as its stream lives on.
        """
        if not self._due():
            return self._verdict
        try:
            with self._enduring():
                live = None
                if self._session_key is not None:
                    with _reading():
                        live = liveness.load(self._request(self._session_key))
                    self._follow(live)
                self._settle(self._judge(live))
        finally:
            return_connections()
        return self._verdict

    async def acheck(self) -> Access:
        """Recheck off the loop when the interval has elapsed, for one interval at most.

        Concurrent callers share one evaluation, the later ones read its verdict.
        """
        if not self._due():
            return self._verdict
        if self._authorizer is None and self._session_key is None:
            return self._record(Access.GRANTED)
        async with self._rechecking:
            if self._due():
                with self._enduring():
                    async with within(_patience(self._interval)):
                        self._settle(await self._ajudge())
            return self._verdict

    async def _ajudge(self) -> _Judged:
        """Read the session and weigh it, asking the worker pool what may query.

        A session that ended is refused here, so a full pool keeps nobody on.
        """
        live = None
        if self._session_key is not None:
            with _reading():
                live = await liveness.aload(self._request(self._session_key))
            self._follow(live)
        baseline, user = self._baseline, self._user
        if baseline is None and isinstance(user, LazyObject):
            return await worker_pool.run(self._judge, live)
        judged = self._weigh(live, baseline or _identity(user))
        if self._authorizer is None or judged.verdict.refused:
            return judged
        return await worker_pool.run(self._ask, judged)

    @contextmanager
    def _enduring(self) -> Generator[None]:
        """Let the last grant stand for one interval over a recheck nothing answered.

        Without a grant, past the session's deadline or after another silence it raises,
        so an outage admits nobody and keeps a revoked visitor for an interval only.
        """
        try:
            yield
        except UnansweredError as error:
            if not self._outlasted(error):
                raise
        except _SILENCE as error:
            if not self._outlasted(error):
                raise UnansweredError(_UNANSWERED) from error

    def _outlasted(self, error: Exception) -> bool:
        """Log a silence and record it under a grant still standing, false for none.

        The first check of a stream finds none, as its verdict was never evaluated.
        """
        deadline = self._expires_at
        if (
            self._verdict is not Access.GRANTED
            or self._due_at == -math.inf
            or (deadline is not None and self._now() >= deadline)
        ):
            _failures.emit(logging.WARNING, "unanswered", _UNANSWERED, (), error)
            return False
        _failures.emit(logging.WARNING, "stands", _STANDS, (), error)
        self._record(Access.UNKNOWN)
        return True

    def _request(self, key: str) -> _Request:
        """Ask for a fresh read when the session's own deadline made the check due."""
        deadline = self._expires_at
        force = deadline is not None and self._now() >= deadline
        return _Request((type(self), key), self.reload, self._interval, force)

    def _due(self) -> bool:
        """Whether to evaluate again, at the interval or at the session's deadline."""
        if self._verdict.refused:
            return False
        now = self._now()
        deadline = self._expires_at
        return now >= self._due_at or (deadline is not None and now >= deadline)

    def _record(self, verdict: Access) -> Access:
        """Store the verdict and schedule the next evaluation."""
        self._verdict = verdict
        self._due_at = self._now() + self._interval
        return verdict

    def _follow(self, live: Live) -> None:
        """Take the deadline the store names, so a session renewed over HTTP stays.

        A session that is gone names none, and the old one still refuses the visitor.
        """
        if live is not None:
            self._expires_at = live[1]

    def _settle(self, judged: _Judged) -> None:
        """Store what a recheck found, in the call the stream still waits for."""
        self._bound = True
        self._baseline = judged.baseline
        if judged.session_key != self._session_key:
            self._session_key = self._expires_at = None
        if judged.verdict is Access.GRANTED:
            self._current = judged.user
        self._record(judged.verdict)

    def _judge(self, live: Live) -> _Judged:
        """Weigh a liveness read, then ask the authorizer about every topic.

        It writes nothing, as the thread it runs on may outlive the recheck.
        """
        return self._ask(self._weigh(live, self._baseline or _identity(self._user)))

    def _weigh(self, live: Live, baseline: _Identity) -> _Judged:
        """Return whether the session stands and the user its grants are asked for.

        A dead session at open binds nothing for an anonymous visitor's stale cookie.
        """
        user, key = self._user, self._session_key
        if key is not None:
            if live is not None and _same(live[0], baseline):
                user = live[0]
            elif self._bound or baseline.signed_in:
                return _Judged(Access.SESSION_REVOKED, user, baseline, key)
            else:
                key = None
        return _Judged(Access.GRANTED, user, baseline, key)

    def _ask(self, judged: _Judged) -> _Judged:
        """Return what the authorizer makes of a session that stands."""
        authorizer = self._authorizer
        if (
            judged.verdict.refused
            or authorizer is None
            or allows(authorizer, judged.user, self._topics)
        ):
            return judged
        return judged._replace(verdict=Access.TOPIC_DENIED)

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
    "allows",
    "liveness",
]
