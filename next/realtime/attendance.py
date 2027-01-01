"""The attendance that keeps one connection counted on its topics."""

import logging
import math
import secrets
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Generator,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from typing import cast

from next.caches import WeakCache
from next.diagnostics import FailureLog
from next.introspect import signature_of
from next.ports import current_clock

from .deadlines import within
from .errors import BrokerConnectionError
from .pool import worker_pool
from .roster import Member, PresenceBroker, presence_broker


logger = logging.getLogger(__name__)
_failures = FailureLog(logger)

_TOUCH_FAILED = "Could not keep the presence of %s, the next heartbeat tries again."
_LEAVE_FAILED = "Could not leave the presence of %r, its TTL forgets the connection."
_LEAVE_TIMED_OUT = (
    "The broker did not confirm a leave in time, its TTL forgets the presence of %s."
)

type UserIdentify = Callable[[object, str], Member | None]
type SubjectIdentify = Callable[[object, str, str], Member | None]
type Identify = UserIdentify | SubjectIdentify
type Subject = str | Callable[[], str]


@dataclass(frozen=True, slots=True)
class Identifier:
    """An identify callable and whether its signature, read once, takes the subject.

    `identify(user, topic)` keeps working beside `identify(user, topic, subject)`.
    """

    function: Identify
    takes_subject: bool

    @classmethod
    def of(cls, identify: "Identify | Identifier") -> "Identifier":
        """Return the identifier of a callable, an identifier as it is."""
        if isinstance(identify, Identifier):
            return identify
        try:
            takes_subject = _ARITY[identify]
        except (KeyError, TypeError):
            takes_subject = _takes_subject(identify)
            with suppress(TypeError):
                _ARITY[identify] = takes_subject
        return cls(identify, takes_subject)

    def __call__(self, user: object, topic: str, subject: str) -> Member | None:
        """Return the member of the user on the topic, passing the subject if taken."""
        if self.takes_subject:
            return cast("SubjectIdentify", self.function)(user, topic, subject)
        return cast("UserIdentify", self.function)(user, topic)


_ARITY: WeakCache[Identify, bool] = WeakCache(depends=())
"""Each identify's signature, read once and dropped with the callable itself."""


def _takes_subject(identify: Identify) -> bool:
    """Whether the callable accepts a third positional argument for the subject."""
    try:
        signature_of(identify).bind(None, "", "")
    except (TypeError, ValueError):
        return False
    return True


def _identities(
    identify: "Identify | Identifier | None",
    user: object,
    topics: Sequence[str],
    subject: Subject,
) -> dict[str, Member | None]:
    """Return the member each topic shows for a user, None everywhere for a count.

    A callable subject is read only for an identify that takes it.
    """
    if identify is None:
        return dict.fromkeys(topics)
    identifier = Identifier.of(identify)
    known = ""
    if identifier.takes_subject:
        known = subject if isinstance(subject, str) else subject()
    return {topic: identifier(user, topic, known) for topic in topics}


def _warn(message: str, topics: str, error: Exception) -> None:
    """Log a broker that failed the presence of `topics`, once for every connection."""
    _failures.emit(logging.WARNING, message, message, (topics,), error)


class Attendance:
    """One connection's presence on its topics, joined, kept fresh and left together.

    A record lapses `ttl_heartbeats` heartbeats past its touch, a pruned one rejoins.
    """

    ttl_heartbeats = 3

    def __init__(
        self,
        broker: PresenceBroker,
        members: Mapping[str, Member | None],
        *,
        heartbeat: float,
        connection: str | None = None,
    ) -> None:
        """Bind the members to one connection id, a fresh one when it is None."""
        self._now = current_clock().now
        self.broker = broker
        self.connection = (
            secrets.token_urlsafe(16) if connection is None else connection
        )
        self.members = dict(members)
        self.ttl = self.ttl_heartbeats * heartbeat
        self._interval = heartbeat
        self._due_at = math.inf

    def join(self) -> None:
        """Record the connection on every topic."""
        for topic, member in self.members.items():
            self.broker.join(topic, self.connection, member, self.ttl)
        self._due_at = self._now() + self._interval

    @property
    def due(self) -> bool:
        """Whether a heartbeat has passed since the last join or touch."""
        return self._now() >= self._due_at

    def touch(self) -> None:
        """Push every deadline out in one round trip, joining where one was pruned.

        A broker that fails is asked again a heartbeat later, as a record outlives that.
        """
        topics = tuple(self.members)
        try:
            for topic in self.broker.touch_all(topics, self.connection, self.ttl):
                self.broker.join(topic, self.connection, self.members[topic], self.ttl)
        except BrokerConnectionError as error:
            _warn(_TOUCH_FAILED, ", ".join(topics), error)
        self._due_at = self._now() + self._interval

    def leave(self) -> None:
        """Forget the connection everywhere, leaving a broker failure to the TTL."""
        for topic in self.members:
            try:
                self.broker.leave(topic, self.connection)
            except BrokerConnectionError as error:
                _warn(_LEAVE_FAILED, topic, error)

    def refreshed[T](self, items: Iterator[T]) -> Iterator[T]:
        """Pass items through, touching once a heartbeat has passed since the last."""
        for item in items:
            if self.due:
                self.touch()
            yield item

    async def ajoin(self) -> None:
        """Record the connection on every topic through the asynchronous API."""
        for topic, member in self.members.items():
            await self.broker.ajoin(topic, self.connection, member, self.ttl)
        self._due_at = self._now() + self._interval

    async def atouch(self) -> None:
        """Push every deadline out in one asynchronous round trip, as `touch` does."""
        topics, ttl = tuple(self.members), self.ttl
        try:
            for topic in await self.broker.atouch_all(topics, self.connection, ttl):
                member = self.members[topic]
                await self.broker.ajoin(topic, self.connection, member, ttl)
        except BrokerConnectionError as error:
            _warn(_TOUCH_FAILED, ", ".join(topics), error)
        self._due_at = self._now() + self._interval

    async def aleave(self) -> None:
        """Forget the connection everywhere within one heartbeat, the TTL after that."""
        try:
            async with within(self._interval):
                for topic in self.members:
                    try:
                        await self.broker.aleave(topic, self.connection)
                    except BrokerConnectionError as error:
                        _warn(_LEAVE_FAILED, topic, error)
        except TimeoutError as error:
            _warn(_LEAVE_TIMED_OUT, ", ".join(self.members), error)

    async def arefreshed[T](self, items: AsyncIterator[T]) -> AsyncIterator[T]:
        """Pass items through, touching asynchronously once a heartbeat has passed."""
        async for item in items:
            if self.due:
                await self.atouch()
            yield item


@contextmanager
def attending[T](
    attendance: Attendance | None, items: Iterator[T]
) -> Generator[Iterator[T]]:
    """Join for the block and yield the items kept fresh, leaving on every way out."""
    if attendance is None:
        yield items
        return
    try:
        attendance.join()
        yield attendance.refreshed(items)
    finally:
        attendance.leave()


@asynccontextmanager
async def aattending[T](
    attendance: Attendance | None, items: AsyncIterator[T], *, refresh: bool = True
) -> AsyncGenerator[AsyncIterator[T]]:
    """Join for the block through the asynchronous API, leaving on every way out.

    Without `refresh` the caller touches from a timer, so delivery never waits on it.
    """
    if attendance is None:
        yield items
        return
    try:
        await attendance.ajoin()
        yield attendance.arefreshed(items) if refresh else items
    finally:
        await attendance.aleave()


def attend(
    broker: object,
    topics: Sequence[str],
    identify: "Identify | Identifier | None",
    user: object,
    *,
    heartbeat: float,
    connection: str | None = None,
    subject: Subject = "",
) -> Attendance:
    """Resolve each topic's member in this thread for a new connection's attendance."""
    capable = presence_broker(broker)
    members = _identities(identify, user, topics, subject)
    return Attendance(capable, members, heartbeat=heartbeat, connection=connection)


async def aattend(
    broker: object,
    topics: Sequence[str],
    identify: "Identify | Identifier | None",
    user: object,
    *,
    heartbeat: float,
    connection: str | None = None,
    subject: Subject = "",
) -> Attendance:
    """Resolve each topic's member on the worker pool, where `identify` may query."""
    capable = presence_broker(broker)
    if identify is None:
        members = _identities(None, user, topics, subject)
    else:
        members = await worker_pool.run(_identities, identify, user, topics, subject)
    return Attendance(capable, members, heartbeat=heartbeat, connection=connection)


__all__ = [
    "Attendance",
    "Identifier",
    "Identify",
    "Subject",
    "aattend",
    "aattending",
    "attend",
    "attending",
]
