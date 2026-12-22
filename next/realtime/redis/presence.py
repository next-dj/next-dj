"""The presence of the Redis broker, each change one script that claims the window."""

import time
from abc import abstractmethod
from collections.abc import Sequence
from typing import Any, override

from next.partial.manager import asset_version
from next.realtime.lifecycle import apublished, published
from next.realtime.messages import Message, validate_topic
from next.realtime.roster import (
    Member,
    Presence,
    PresenceWindow,
    encode_member,
    snapshot_message,
)

from .clients import AsyncCommands, Commands
from .codec import decode_presence, encode_presence_head
from .commands import ScriptCall, milliseconds
from .scripts import ANNOUNCE, JOIN, LEAVE, SNAPSHOT, TOUCH


class RedisPresence(PresenceWindow):
    """Keep the attendance of every topic in Redis, under the hash tag of the topic."""

    @abstractmethod
    def topic_key(self, kind: str, topic: str) -> str:
        """Return a key of a topic, hash-tagged into one Cluster slot."""

    @abstractmethod
    def _channel(self, topic: str) -> str:
        """Return the channel the messages of a topic are published on."""

    @abstractmethod
    def _commands(self) -> Commands:
        """Return the commands of the pool every thread shares."""

    @abstractmethod
    def _loop_commands(self) -> AsyncCommands:
        """Return the commands of the running event loop's pool."""

    def join(
        self, topic: str, connection: str, member: Member | None, ttl: float
    ) -> None:
        """Record a connection in one script that also prunes and claims the window."""
        call = self._join(topic, connection, member, ttl)
        self._after_join(topic, claimed=self._commands().run(call))

    async def ajoin(
        self, topic: str, connection: str, member: Member | None, ttl: float
    ) -> None:
        """Record a connection through this loop's client."""
        call = self._join(topic, connection, member, ttl)
        self._after_join(topic, claimed=await self._loop_commands().run(call))

    def touch(self, topic: str, connection: str, ttl: float) -> bool:
        """Push a deadline out in one script, False once the record was pruned."""
        row = self._commands().run(self._touch(topic, connection, ttl))
        return not self._after_touch((topic,), (row,))

    async def atouch(self, topic: str, connection: str, ttl: float) -> bool:
        """Push a deadline out through this loop's client."""
        row = await self._loop_commands().run(self._touch(topic, connection, ttl))
        return not self._after_touch((topic,), (row,))

    def touch_all(
        self, topics: Sequence[str], connection: str, ttl: float
    ) -> tuple[str, ...]:
        """Touch every topic in one pipeline, returning those pruned."""
        calls = [self._touch(topic, connection, ttl) for topic in topics]
        return self._after_touch(topics, self._commands().run_all(calls))

    async def atouch_all(
        self, topics: Sequence[str], connection: str, ttl: float
    ) -> tuple[str, ...]:
        """Touch every topic in one pipeline of this loop's client."""
        calls = [self._touch(topic, connection, ttl) for topic in topics]
        return self._after_touch(topics, await self._loop_commands().run_all(calls))

    def leave(self, topic: str, connection: str) -> None:
        """Forget a connection in one script that also prunes and claims the window."""
        call = self._leave(topic, connection)
        self._after_leave(topic, *self._commands().run(call))

    async def aleave(self, topic: str, connection: str) -> None:
        """Forget a connection through this loop's client."""
        call = self._leave(topic, connection)
        self._after_leave(topic, *await self._loop_commands().run(call))

    def presence(self, topic: str) -> Presence:
        """Count the unexpired attendees and read the first identified members."""
        return self._commands().run(self._snapshot(topic))

    async def apresence(self, topic: str) -> Presence:
        """Read the presence of a topic through this loop's client."""
        return await self._loop_commands().run(self._snapshot(topic))

    @override
    def announce_presence(self, topic: str) -> None:
        """Read the snapshot and publish it in one script, so windows keep change order.

        The script skips a topic whose last change some process already announced.
        """
        message = self._commands().run(self._announcement(topic))
        if message is not None:
            published(self, message)

    @override
    async def aannounce_presence(self, topic: str) -> None:
        """Announce through this loop's client, the sync receivers run off the loop."""
        message = await self._loop_commands().run(self._announcement(topic))
        if message is not None:
            await apublished(self, message)

    def _after_join(self, topic: str, *, claimed: bool) -> None:
        """Schedule the snapshot of the window a join claimed."""
        if claimed:
            self.schedule_presence(topic)

    def _after_touch(
        self, topics: Sequence[str], rows: Sequence[tuple[int, int]]
    ) -> tuple[str, ...]:
        """Schedule the claimed windows and return the topics that held no record."""
        pruned: list[str] = []
        for topic, (present, claimed) in zip(topics, rows, strict=True):
            if claimed:
                self.schedule_presence(topic)
            if not present:
                pruned.append(topic)
        return tuple(pruned)

    def _after_leave(self, topic: str, claimed: int, wait: int) -> None:
        """Schedule the claimed window, or a snapshot once another process's closes.

        A topic left empty gets no touch, so it cannot wait for one to heal its count.
        """
        if claimed:
            self.schedule_presence(topic)
        elif wait > 0:
            self.presence_schedule.schedule(topic, wait / 1000)

    def _join(
        self, topic: str, connection: str, member: Member | None, ttl: float
    ) -> ScriptCall[bool]:
        encoded = encode_member(member, self.presence_limits.member_bytes) or ""
        args = [connection, milliseconds(ttl), encoded, self._window()]
        return ScriptCall(JOIN, self._record_keys(topic), args, bool)

    def _touch(
        self, topic: str, connection: str, ttl: float
    ) -> ScriptCall[tuple[int, int]]:
        args = [connection, milliseconds(ttl), self._window()]
        return ScriptCall(TOUCH, self._record_keys(topic), args, _pair)

    def _leave(self, topic: str, connection: str) -> ScriptCall[tuple[int, int]]:
        args = [connection, self._window()]
        return ScriptCall(LEAVE, self._record_keys(topic), args, _pair)

    def _snapshot(self, topic: str) -> ScriptCall[Presence]:
        args = [str(self.presence_limits.size)]
        return ScriptCall(SNAPSHOT, self._snapshot_keys(topic), args, decode_presence)

    def _announcement(self, topic: str) -> ScriptCall[Message | None]:
        """Publish the snapshot and return its message, None for one already out."""
        published_at = time.time()
        version = asset_version()

        def parse(row: Sequence[Any] | None) -> Message | None:
            if row is None:
                return None
            return snapshot_message(topic, decode_presence(row), published_at, version)

        keys = [*self._snapshot_keys(topic), self.topic_key("state", topic)]
        head = encode_presence_head(topic, version, published_at)
        args = [str(self.presence_limits.size), self._channel(topic), head]
        return ScriptCall(ANNOUNCE, keys, args, parse)

    def _window(self) -> str:
        return milliseconds(self.presence_limits.window)

    def _record_keys(self, topic: str) -> list[str]:
        """Return every presence key of a topic.

        The state hash counts the changes and the order set ranks attendees by arrival.
        """
        validate_topic(topic)
        return [
            self.topic_key(kind, topic)
            for kind in (
                "presence",
                "members",
                "window",
                "identified",
                "attendees",
                "holders",
                "state",
                "order",
            )
        ]

    def _snapshot_keys(self, topic: str) -> list[str]:
        """Return the unnamed connections, the attendees and their arrival order."""
        validate_topic(topic)
        return [
            self.topic_key(kind, topic) for kind in ("presence", "attendees", "order")
        ]


def _pair(row: Sequence[int]) -> tuple[int, int]:
    """Return the two integers a script replied with."""
    first, second = row
    return first, second


__all__ = ["RedisPresence"]
