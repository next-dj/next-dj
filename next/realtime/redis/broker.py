"""Redis broker using atomic sequence assignment and topic publication."""

import importlib
import importlib.util
import time
from collections.abc import Generator, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import cast, override

from django.conf import settings
from django.core.checks import CheckMessage
from django.core.exceptions import ImproperlyConfigured

from next.bridge.workers import shared_pool
from next.partial.envelope import Envelope
from next.realtime.backends import BrokerBackend
from next.realtime.codes import E_REALTIME_REDIS_PACKAGE_MISSING
from next.realtime.hub import BrokerFeed, PerLoop
from next.realtime.messages import Message, Position, validate_topic, validate_topics
from next.realtime.replay import INCOMPLETE, Replay, replay_window
from next.realtime.roster import Scheduler

from .clients import (
    COMMANDS_EXHAUSTED,
    STREAMS_EXHAUSTED,
    AsyncClient,
    AsyncCommands,
    Commands,
    Failures,
    LoopClients,
    SyncClient,
    ThreadClients,
)
from .commands import ScriptCall, fan_out, milliseconds, missed, position, publication
from .options import OPTIONS, REPORTS, RedisOptions
from .presence import RedisPresence
from .pubsub import Reader, RedisFeed


class RedisBroker(BrokerBackend, RedisPresence):
    """Deliver messages across processes through Redis Pub/Sub.

    A loop reads its topics over one Pub/Sub connection, apart from the command pool.
    """

    option_section = OPTIONS
    option_reports = REPORTS

    def __init__(
        self,
        config: Mapping[str, object] | None = None,
        *,
        replay: Mapping[str, object] | None = None,
        presence: Mapping[str, object] | None = None,
        schedule: Scheduler | None = None,
    ) -> None:
        """Create the sync Redis clients and prepare per-loop async clients.

        `schedule` builds the presence schedule, a thread of its own when None.
        """
        super().__init__(config)
        try:
            redis = importlib.import_module("redis")
            redis_asyncio = importlib.import_module("redis.asyncio")
        except ImportError as exc:
            msg = (
                "RedisBroker requires the optional dependency. Install next.dj[broker]."
            )
            raise ImproperlyConfigured(msg) from exc
        self._settings = RedisOptions.read(self.options)
        self.replay_size, self.replay_ttl = replay_window(replay)
        self._log_window = (str(self.replay_size), milliseconds(self.replay_ttl))
        self._modules = (redis, redis_asyncio)
        self._failures = Failures(redis.exceptions, COMMANDS_EXHAUSTED)
        self._stream_failures = Failures(redis.exceptions, STREAMS_EXHAUSTED)
        self._threads = ThreadClients(
            cast(
                "SyncClient", self._client(self._settings.commands, asynchronous=False)
            ),
            cast(
                "SyncClient", self._client(self._settings.streams, asynchronous=False)
            ),
            self._failures,
        )
        self._loops: PerLoop[LoopClients] = PerLoop(self._new_loop_clients)
        self.keep_presence(presence, schedule)

    @classmethod
    @override
    def check_options(cls, options: Mapping[str, object]) -> list[CheckMessage]:
        """Check every option against its shape, and that redis is installed."""
        errors = super().check_options(options)
        if importlib.util.find_spec("redis") is None:
            errors.append(
                E_REALTIME_REDIS_PACKAGE_MISSING.emit(
                    "NEXT_FRAMEWORK['REALTIME'] selects RedisBroker but the redis "
                    "package is not installed.",
                    hint="Install next.dj[broker].",
                    obj=settings,
                )
            )
        return errors

    def create_client(
        self, url: str, options: Mapping[str, object], *, asynchronous: bool
    ) -> object:
        """Build a sync or a per-loop async client from the URL and client options.

        A subclass overrides it to reach Redis through Sentinel or Cluster instead.
        """
        module = self._modules[1] if asynchronous else self._modules[0]
        return module.Redis.from_url(url, **options)

    def _client(self, options: Mapping[str, object], *, asynchronous: bool) -> object:
        """Build one client, its options copied so an override may change them."""
        return self.create_client(
            self._settings.url, dict(options), asynchronous=asynchronous
        )

    def _new_loop_clients(self) -> LoopClients:
        """Build the async command and stream clients of the running loop."""
        return LoopClients(
            cast(
                "AsyncClient", self._client(self._settings.commands, asynchronous=True)
            ),
            cast(
                "AsyncClient", self._client(self._settings.streams, asynchronous=True)
            ),
            self._failures,
        )

    @override
    def _commands(self) -> Commands:
        """Return the commands of the pool every thread shares."""
        return self._threads.commands

    @override
    def _loop_commands(self) -> AsyncCommands:
        """Return the commands of the running event loop's pool."""
        return self._loops.get().commands

    @override
    def publish(self, topic: str, envelope: Envelope, *, gap: int = 0) -> Message:
        """Atomically number and publish one envelope on a topic."""
        return self._commands().run(self._publication(topic, envelope, gap))

    @override
    async def apublish(
        self, topic: str, envelope: Envelope, *, gap: int = 0
    ) -> Message:
        """Atomically number and publish one envelope through this loop's client."""
        return await self._loop_commands().run(self._publication(topic, envelope, gap))

    def _publication(
        self, topic: str, envelope: Envelope, gap: int
    ) -> ScriptCall[Message]:
        """Build the script that numbers, logs and publishes an envelope."""
        envelope = self.validate_publication(topic, envelope)
        message = Message(topic, 0, envelope, time.time())
        return publication(
            self._log_keys(topic), self._channel(topic), message, self._log_window, gap
        )

    @override
    def broadcast(self, topic: str, envelope: Envelope) -> Message:
        """Publish an envelope on the topic channel alone, unnumbered and unlogged."""
        envelope = self.validate_publication(topic, envelope)
        message = Message(topic, 0, envelope, time.time())
        return self._commands().run(fan_out(self._channel(topic), message))

    @override
    def subscribe(
        self, topics: Sequence[str], *, timeout: float
    ) -> AbstractContextManager[Iterator[Message | None]]:
        """Subscribe to Redis topic channels once Redis confirms every channel."""
        selected = validate_topics(topics, at_least_one=True)
        channels = [self._channel(topic) for topic in selected]

        @contextmanager
        def subscription() -> Generator[Iterator[Message | None]]:
            pubsub = self._threads.pubsub()
            try:
                reader = Reader(pubsub, probe=timeout, failures=self._stream_failures)
                yield reader.subscribe(channels)
            finally:
                pubsub.close()

        return subscription()

    @override
    def open_feed(self, probe: float) -> BrokerFeed:
        """Open the running loop's feed on one connection of its stream pool."""
        return RedisFeed(
            self._loops.get().pubsub(),
            self._channel,
            probe=probe,
            failures=self._stream_failures,
        )

    @override
    def positions(self, topics: Sequence[str]) -> dict[str, Position]:
        """Read every topic position in one pipelined round trip."""
        selected = validate_topics(topics)
        calls = [position(self.topic_key("seq", topic)) for topic in selected]
        return dict(zip(selected, self._commands().run_all(calls), strict=True))

    @override
    async def apositions(self, topics: Sequence[str]) -> dict[str, Position]:
        """Read every topic position in one pipelined round trip asynchronously."""
        selected = validate_topics(topics)
        calls = [position(self.topic_key("seq", topic)) for topic in selected]
        found = await self._loop_commands().run_all(calls)
        return dict(zip(selected, found, strict=True))

    def replay(self, topic: str, after: Position) -> Replay:
        """Read the position and only the missed tail of the log in one script."""
        validate_topic(topic)
        if not self.replay_size:
            return INCOMPLETE
        return self._commands().run(missed(self._log_keys(topic), after))

    async def areplay(self, topic: str, after: Position) -> Replay:
        """Read the position and the missed tail through this loop's client."""
        validate_topic(topic)
        if not self.replay_size:
            return INCOMPLETE
        return await self._loop_commands().run(missed(self._log_keys(topic), after))

    @override
    def close(self) -> None:
        """Close the hubs and the clients on their loops, then the sync pools."""
        self.presence_schedule.close()
        self.hubs.close()
        self._loops.close()
        self._threads.close()

    @override
    async def aclose(self) -> None:
        """Announce the pending snapshots, close hubs and clients on their loops.

        The sync pools close in a worker thread, so the loop never blocks on them.
        """
        await self.presence_schedule.aclose(self.aannounce_presence)
        await self.hubs.aclose()
        await self._loops.aclose()
        await shared_pool.offload(self._threads.close)

    @override
    def topic_key(self, kind: str, topic: str) -> str:
        """Return a key of a topic, hash-tagged into one Cluster slot.

        Every script on a topic touches several of its keys, so they must share it.
        """
        return f"{self._settings.prefix}:{kind}:{{{topic}}}"

    def _log_keys(self, topic: str) -> list[str]:
        """Return the sequence and the replay log of a topic."""
        return [self.topic_key("seq", topic), self.topic_key("log", topic)]

    @override
    def _channel(self, topic: str) -> str:
        """Return the channel the messages of a topic are published on."""
        return f"{self._settings.prefix}:topic:{topic}"


__all__ = ["RedisBroker"]
