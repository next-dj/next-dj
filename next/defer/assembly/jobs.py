"""The run of a session's jobs, its request state, scope, coordinator and slot."""

import asyncio
import contextvars
from collections.abc import AsyncGenerator, Generator, Iterator
from concurrent.futures import Future, InvalidStateError
from contextlib import aclosing, asynccontextmanager, closing, contextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Protocol

from django.http import HttpRequest

from next.boundaries.failures import ErrorKind
from next.bridge.context import ContextSnapshot
from next.bridge.deadline import due
from next.bridge.loop import background_loop, running_loop
from next.bridge.request import wait
from next.caches import FORK
from next.conf.compression import compression_settings
from next.defer.connections import Outlived, capture_states, lane_facts, settle_request
from next.defer.coordinator import Coordinator, Finish
from next.defer.ledger import ResponseJobs
from next.defer.markers import LaneFacts, Piece
from next.defer.policy import (
    DeliveryDecision,
    DeliveryFacts,
    StreamSlot,
    open_streams,
    stream_limit,
)
from next.defer.response import StreamGrant
from next.deps.cache import render_dep_cache, request_memo
from next.deps.loader import open_loaders
from next.deps.runner import batch_scope
from next.deps.scope import RequestScope
from next.pages.responses import shared_render
from next.transactions.hooks import leave_block

from .outcomes import Outcomes


_closing: set[Future[None]] = set()
FORK.attach(_closing.clear)


class Holder(Protocol):
    """A render holding the slot its policy reserved, until a response takes it."""

    slot: StreamSlot | None

    def release(self) -> None:
        """Give back the slot no stream response took."""


def _snapshot() -> ContextSnapshot:
    """Return the context of the view for its jobs, outside the block the view runs."""
    context = contextvars.copy_context()
    context.run(leave_block)
    return ContextSnapshot(context)


def prepare(
    session: ResponseJobs, request: HttpRequest | None, *, stream: bool = False
) -> LaneFacts:
    """Store the facts, captures and snapshot of the view, settling what jobs share.

    Request state settles when a job may take the pool, and always before a stream.
    """
    facts = lane_facts(request)
    states = capture_states(request)
    if request is not None and (
        stream or any(facts.rule(job.options) is None for job in session.jobs)
    ):
        shared = not stream and shared_render(request)
        settle_request(request, stream=stream, shared=shared)
    session.facts = facts
    session.threads = states.threads
    session.connections = states.connections
    session.snapshot = _snapshot()
    memo = request_memo.get()
    session.scope = batch_scope.get() if memo is None else memo.scope
    if session.scope is not None:
        open_loaders(session.scope, session.snapshot)
    return facts


def _own_scope(
    session: ResponseJobs, request: HttpRequest | None, loop: asyncio.AbstractEventLoop
) -> RequestScope:
    """Give the jobs of `session` a request scope of their own on `loop`.

    The page scope closed before the shell rendered, so their loaders batch in this one.
    """
    scope = RequestScope(render_dep_cache(request), loop=loop)
    snapshot = session.snapshot
    if snapshot is None:
        snapshot = session.snapshot = _snapshot()
    snapshot.context.run(batch_scope.set, scope)
    session.scope = scope
    open_loaders(scope, snapshot)
    return scope


def _close_on(scope: RequestScope, loop: asyncio.AbstractEventLoop) -> Future[None]:
    """Close `scope` on `loop` from any thread, its callbacks run even if cancelled.

    The close starts eagerly, so a cancel that lands before it ran stops only its waits.
    """
    closed: Future[None] = Future()
    closing = scope.close()

    def begin() -> None:
        task = asyncio.Task(closing, loop=loop, eager_start=True)
        task.add_done_callback(partial(_settle_close, closed))
        closed.add_done_callback(partial(_cancel_close, loop, task))

    # The calling thread's context may refuse a thread-sensitive hop the close takes.
    loop.call_soon_threadsafe(begin, context=contextvars.Context())
    return closed


def _settle_close(closed: Future[None], task: asyncio.Task[None]) -> None:
    """Hand the outcome of the close `task` to the future its caller waits on."""
    with suppress(InvalidStateError):
        if task.cancelled():
            closed.cancel()
        elif (error := task.exception()) is not None:
            closed.set_exception(error)
        else:
            closed.set_result(None)


def _cancel_close(
    loop: asyncio.AbstractEventLoop, task: asyncio.Task[None], closed: Future[None]
) -> None:
    """Cancel the close `task` on its loop once its caller gave up waiting."""
    if closed.cancelled():
        loop.call_soon_threadsafe(task.cancel)


@contextmanager
def _job_scope(session: ResponseJobs, request: HttpRequest | None) -> Generator[None]:
    """Hold a scope for the jobs a thread drives, closed after them.

    An untouched scope closes here, any other on its loop, awaited until `due` off it.
    """
    if session.scope is not None:
        yield
        return
    loop = background_loop.get()
    scope = _own_scope(session, request, loop)
    try:
        yield
    finally:
        if not scope.close_unused():
            closed = _close_on(scope, loop)
            if running_loop() is loop:
                _closing.add(closed)
                closed.add_done_callback(_closing.discard)
            else:
                wait(closed, until=due(), cancel=closed.cancel)
                closed.result()


@asynccontextmanager
async def _ajob_scope(
    session: ResponseJobs, request: HttpRequest
) -> AsyncGenerator[None]:
    """Hold a scope for jobs the running loop drives, closed after them."""
    if session.scope is not None:
        yield
        return
    scope = _own_scope(session, request, asyncio.get_running_loop())
    try:
        yield
    finally:
        await scope.close()


def _coordinator() -> Coordinator:
    """Return a coordinator whose outcomes ready within `COALESCE` share a write."""
    return Coordinator(coalesce=compression_settings().coalesce)


def batches(
    request: HttpRequest | None, session: ResponseJobs
) -> Iterator[tuple[Piece, ...]]:
    """Run the jobs of `session` in parallel and yield their pieces batch by batch.

    A job the run handed no piece for settles last as an `error`, so no wrapper loads.
    """
    prepare(session, request)
    outcomes = Outcomes(session, request)
    coordinator = _coordinator()
    with (
        _job_scope(session, request),
        closing(coordinator.run(session, buffered=True)) as emits,
    ):
        for emit in emits:
            yield tuple(outcomes.take(item) for item in emit.items)
    rest = outcomes.unsettled(ErrorKind.ERROR)
    if rest:
        yield rest


def grant(
    holder: Holder,
    delivered: DeliveryDecision,
    boundaries: tuple[tuple[str, str], ...],
    page_path: Path | None,
) -> StreamGrant:
    """Return what the stream response built next takes over, the slot of `holder`.

    The holder keeps the slot until the response is built, then lets go of it.
    """
    reason = delivered.reason
    return StreamGrant(holder.slot, page_path, delivered.delivery, reason, boundaries)


def boundaries(session: ResponseJobs) -> tuple[tuple[str, str], ...]:
    """Return the name and the mode of each boundary `session` queued."""
    return tuple((job.site.name, job.site.mode.value) for job in session.jobs)


def reserved(facts: DeliveryFacts) -> StreamSlot | None:
    """Reserve a stream slot under `MAX_STREAMS`, `None` when none is free."""
    return open_streams.acquire(stream_limit(facts.server))


class StreamSource:
    """The settled jobs of one page stream, read by its response batch by batch.

    Its jobs run after the view, so their facts drop the atomic blocks since committed.
    """

    __slots__ = ("coordinator", "outcomes", "outlived", "request", "session")

    def __init__(self, session: ResponseJobs, request: HttpRequest) -> None:
        """Hold the session and the coordinator, built on the request thread."""
        self.session = session
        self.request = request
        self.coordinator = _coordinator()
        self.outcomes = Outcomes(session, request, streamed=True)
        facts = session.facts
        self.outlived = Outlived(() if facts is None else facts.atomic)

    def _settle(self) -> None:
        """Give the jobs the facts of the state they run in, once the view returned."""
        facts = self.session.facts
        if facts is not None:
            self.session.facts = self.outlived.facts(facts)

    @property
    def finish(self) -> Finish | None:
        """Return how the run finished and its counts, `None` before it finished."""
        return self.coordinator.finish

    @property
    def failed(self) -> bool:
        """Whether the machinery of the run failed and stopped the jobs it held."""
        return self.coordinator.failed

    def unsettled(self, kind: ErrorKind) -> tuple[Piece, ...]:
        """Return a piece of `kind` for each boundary the run handed no piece for."""
        return self.outcomes.unsettled(kind)

    def pinning_rule(self) -> str | None:
        """Return the request-lane rule pinning a job, read in the state jobs run in."""
        self._settle()
        facts = self.session.facts
        return None if facts is None else _request_lane(facts, self.session)

    def run(
        self, *, idle: float | None = None
    ) -> Generator[tuple[Piece, ...], None, None]:
        """Yield the pieces of each batch on the request thread, an idle one empty."""
        self._settle()
        outcomes = self.outcomes
        with (
            _job_scope(self.session, self.request),
            closing(self.coordinator.run(self.session, idle=idle)) as emits,
        ):
            for emit in emits:
                yield tuple(outcomes.take(item) for item in emit.items)

    async def arun(self) -> AsyncGenerator[tuple[Piece, ...], None]:
        """Yield the pieces of each batch on the server loop."""
        self._settle()
        outcomes = self.outcomes
        async with (
            _ajob_scope(self.session, self.request),
            aclosing(self.coordinator.arun(self.session)) as emits,
        ):
            async for emit in emits:
                yield tuple([await outcomes.atake(item) for item in emit.items])


def _request_lane(facts: LaneFacts, session: ResponseJobs) -> str | None:
    """Return the request-lane rule that pins a job of the stream, `None` for none."""
    rules = (facts.rule(job.options) for job in session.jobs)
    return next((rule.value for rule in rules if rule is not None), None)


__all__ = [
    "Holder",
    "StreamSource",
    "batches",
    "boundaries",
    "grant",
    "prepare",
    "reserved",
]
