"""The Redis clients of a broker and how a command runs on a sync or an async one."""

import logging
from collections.abc import Awaitable, Coroutine, Sequence
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from types import ModuleType, TracebackType
from typing import Any, Final, Protocol

from next.realtime.errors import BrokerConnectionError

from .commands import Call, ScriptCall
from .pubsub import AsyncPubSub, PubSub


logger = logging.getLogger(__name__)

COMMANDS_EXHAUSTED: Final = (
    "The Redis connection pool is exhausted, raise max_connections in "
    "REALTIME.BROKER.OPTIONS.CLIENT."
)
STREAMS_EXHAUSTED: Final = (
    "The Redis subscription pool is exhausted, so a new stream is refused. Raise "
    "REALTIME.BROKER.OPTIONS.SUBSCRIBE_MAX_CONNECTIONS to serve more blocking streams."
)


class LuaScript[R](Protocol):
    """A script registered on a client, called with its keys and arguments."""

    def __call__(self, *, keys: list[str], args: list[str], client: object) -> R:
        """Run the script through its SHA, queued on `client` when it is a pipeline."""


class SyncPipeline(Protocol):
    """The commands of one sync pipeline."""

    def execute(self, *, raise_on_error: bool) -> list[Any]:
        """Send the queued commands and return their replies or errors in order."""


class AsyncPipeline(Protocol):
    """The commands of one async pipeline."""

    def execute(self, *, raise_on_error: bool) -> Awaitable[list[Any]]:
        """Send the queued commands and return their replies or errors in order."""


class SyncClient(Protocol):
    """What the broker asks of a sync client besides the commands it calls by name."""

    def register_script(self, script: str) -> LuaScript[Any]:
        """Return a handle that runs `script`."""

    def pipeline(self, *, transaction: bool) -> AbstractContextManager[SyncPipeline]:
        """Open a pipeline."""

    def pubsub(self) -> PubSub:
        """Open a subscription."""

    def close(self) -> None:
        """Close the pool."""


class AsyncClient(Protocol):
    """What the broker asks of an async client besides the commands it calls by name."""

    def register_script(self, script: str) -> LuaScript[Awaitable[Any]]:
        """Return a handle that runs `script`."""

    def pipeline(
        self, *, transaction: bool
    ) -> AbstractAsyncContextManager[AsyncPipeline]:
        """Open a pipeline."""

    def pubsub(self) -> AsyncPubSub:
        """Open a subscription."""

    def aclose(self) -> Coroutine[Any, Any, None]:
        """Close the pool."""


class Failures:
    """Re-raise a Redis transport or server availability error as a broker error.

    A replica, a full memory or a cluster mid-failover replies with one of these.
    """

    def __init__(self, exceptions: ModuleType, exhausted: str) -> None:
        """Translate the errors of redis-py, an exhausted pool into `exhausted`."""
        self._errors: tuple[type[Exception], ...] = (
            exceptions.ConnectionError,
            exceptions.TimeoutError,
            exceptions.ReadOnlyError,
            exceptions.OutOfMemoryError,
            exceptions.ClusterDownError,
            exceptions.TryAgainError,
        )
        self._no_script: type[Exception] = exceptions.NoScriptError
        self._full: type[Exception] = exceptions.MaxConnectionsError
        self._exhausted = exhausted

    def __enter__(self) -> None:
        """Enter a guarded Redis call."""

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Translate a transport failure so callers catch one broker error type."""
        if isinstance(error, self._errors):
            if isinstance(error, self._full):
                logger.warning(self._exhausted)
                raise BrokerConnectionError(self._exhausted) from error
            msg = f"The Redis broker connection failed: {error}"
            raise BrokerConnectionError(msg) from error

    def unloaded(self, reply: object) -> bool:
        """Whether a pipelined script met a node without it, raising any other error.

        A Redis Cluster pipeline leaves the loading to its caller.
        """
        if isinstance(reply, self._no_script):
            return True
        if isinstance(reply, Exception):
            with self:
                raise reply
        return False


class _Scripts[R]:
    """The scripts a client ran so far, each registered once."""

    def __init__(self, client: "SyncClient | AsyncClient") -> None:
        self._client: Any = client
        self._known: dict[str, LuaScript[R]] = {}

    def send(self, call: Call[Any], target: object) -> R:
        """Start `call` on `target`, the client itself or one of its pipelines."""
        if not isinstance(call, ScriptCall):
            reply: R = call.send(target)
            return reply
        script = self._known.get(call.lua)
        if script is None:
            script = self._known[call.lua] = self._client.register_script(call.lua)
        return script(keys=call.keys, args=call.args, client=target)


class Commands:
    """Run commands on the pool the threads of a process share."""

    def __init__(self, client: SyncClient, failures: Failures) -> None:
        """Send every command through `client`."""
        self._client = client
        self._failures = failures
        self._scripts: _Scripts[Any] = _Scripts(client)

    def run[T](self, call: Call[T]) -> T:
        """Run one command and return its parsed reply."""
        with self._failures:
            reply = self._scripts.send(call, self._client)
        return call.parse(reply)

    def run_all[T](self, calls: Sequence[Call[T]]) -> list[T]:
        """Run the commands in one pipeline, a script a node lacks again on its own."""
        with self._failures, self._client.pipeline(transaction=False) as pipe:
            for call in calls:
                self._scripts.send(call, pipe)
            replies = pipe.execute(raise_on_error=False)
        return [
            self.run(call) if self._failures.unloaded(reply) else call.parse(reply)
            for call, reply in zip(calls, replies, strict=True)
        ]


class AsyncCommands:
    """Run commands on the pool of one event loop."""

    def __init__(self, client: AsyncClient, failures: Failures) -> None:
        """Send every command through `client`."""
        self._client = client
        self._failures = failures
        self._scripts: _Scripts[Awaitable[Any]] = _Scripts(client)

    async def run[T](self, call: Call[T]) -> T:
        """Run one command and return its parsed reply."""
        with self._failures:
            reply = await self._scripts.send(call, self._client)
        return call.parse(reply)

    async def run_all[T](self, calls: Sequence[Call[T]]) -> list[T]:
        """Run the commands in one pipeline, a script a node lacks again on its own.

        A script queues as a coroutine, while awaiting a pipeline would restart it.
        """
        with self._failures:
            async with self._client.pipeline(transaction=False) as pipe:
                for call in calls:
                    queued = self._scripts.send(call, pipe)
                    if isinstance(call, ScriptCall):
                        await queued
                replies = await pipe.execute(raise_on_error=False)
        return [
            await self.run(call)
            if self._failures.unloaded(reply)
            else call.parse(reply)
            for call, reply in zip(calls, replies, strict=True)
        ]


class ThreadClients:
    """The sync pools of a process, blocking streams apart from the commands."""

    def __init__(
        self, client: SyncClient, streams: SyncClient, failures: Failures
    ) -> None:
        """Hold both pools and run the commands on the first."""
        self._client = client
        self._streams = streams
        self.commands = Commands(client, failures)

    def pubsub(self) -> PubSub:
        """Open a subscription on the stream pool."""
        return self._streams.pubsub()

    def close(self) -> None:
        """Close the command pool and the stream pool."""
        try:
            self._client.close()
        finally:
            self._streams.close()


class LoopClients:
    """The async pools of one event loop, its stream connection apart from commands."""

    def __init__(
        self, client: AsyncClient, streams: AsyncClient, failures: Failures
    ) -> None:
        """Hold both pools and run the commands on the first."""
        self._client = client
        self._streams = streams
        self.commands = AsyncCommands(client, failures)

    def pubsub(self) -> AsyncPubSub:
        """Open a subscription on the stream pool."""
        return self._streams.pubsub()

    async def aclose(self) -> None:
        """Close the command pool and the stream pool of the loop."""
        try:
            await self._client.aclose()
        finally:
            await self._streams.aclose()


__all__ = [
    "COMMANDS_EXHAUSTED",
    "STREAMS_EXHAUSTED",
    "AsyncClient",
    "AsyncCommands",
    "Commands",
    "Failures",
    "LoopClients",
    "SyncClient",
    "ThreadClients",
]
