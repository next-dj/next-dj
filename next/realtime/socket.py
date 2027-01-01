"""The realtime topic protocol over any WebSocket, spoken through a two-method port."""

import asyncio
import logging
import secrets
import time
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, Final, NoReturn, Protocol, Self

from next.partial.manager import partial_backend_manager
from next.ports import current_clock

from . import frames
from .access import Access, AccessCheck, SocketAccessCheck
from .attendance import Attendance, Identifier, aattend, aattending
from .backends import BrokerBackend
from .binding import opaque_subject, ticket_binding
from .deadlines import pause, within
from .errors import InvalidTicketError
from .frames import (
    Close,
    FrameError,
    Ping,
    Pong,
    Refusal,
    Reply,
    Request,
    Subscribe,
    Up,
    UpstreamError,
)
from .handlers import Upstream, dispatch as dispatch_upstream
from .lifecycle import OUTAGES, StreamLifecycle, arejected, log_outage
from .limits import SocketLimits, TokenBucket, TunnelLimits, heartbeat_seconds
from .manager import current_broker
from .messages import Message, Position
from .outbox import View, outbox
from .pool import Lease, handler_pool, worker_pool
from .replay import acatch_up
from .roster import subscriber_snapshot
from .signals import UnsubscribeReason
from .tickets import TicketClaims, resolve_claims, resolve_identify, verify_ticket
from .tunnel import Tunnel


if TYPE_CHECKING:
    from .access import TopicAuthorizer
    from .tickets import TopicTransform


logger = logging.getLogger(__name__)

_CLOSE_CODES = {
    Access.SESSION_REVOKED: Close.SESSION,
    Access.TOPIC_DENIED: Close.TOPIC_DENIED,
}
_REASONS = {
    Close.PROTOCOL: "protocol",
    Close.SESSION: "auth",
    Close.TOPIC_DENIED: "auth",
    Close.RATE_LIMITED: "limit",
}
_LEFT: dict[int | None, UnsubscribeReason] = {
    None: UnsubscribeReason.CLIENT,
    Close.SESSION: UnsubscribeReason.REVOKED,
    Close.TOPIC_DENIED: UnsubscribeReason.REVOKED,
}


class SocketPort(Protocol):
    """The two operations a `TopicSocket` needs from an accepted WebSocket.

    `send` raises `OSError` once the peer is gone, and `close` must tolerate that.
    """

    async def send(self, text: str) -> None:
        """Send one text frame."""

    async def close(self, code: int) -> None:
        """Close the WebSocket with a close code."""


@dataclass(frozen=True, slots=True)
class Handshake:
    """The credential a WebSocket was accepted for, the one its ticket was issued under.

    `subject` is the opaque id handlers see, `credential` stays with the rechecks.
    """

    credential: str = field(repr=False)
    user: object
    expires_at: float | None
    subject: str = field(init=False)

    def __post_init__(self) -> None:
        """Derive the opaque subject once, so no handler needs the credential."""
        object.__setattr__(self, "subject", opaque_subject(self.credential))

    @classmethod
    async def from_cookies(cls, cookies: Mapping[str, str]) -> Self | None:
        """Load the ticket binding's credential and live user, or None without one.

        Both reads take one trip to the worker pool, none without a cookie at all.
        """
        if not cookies:
            return None
        return await worker_pool.run(cls._from_cookies, cookies)

    @classmethod
    def _from_cookies(cls, cookies: Mapping[str, str]) -> Self | None:
        binding = ticket_binding()
        credential = binding.credential(cookies)
        if credential is None:
            return None
        live = binding.live(credential)
        if live is None:
            return None
        user, left = live
        expires_at = None if left is None else current_clock().now() + left
        return cls(credential, user, expires_at)


_MIN_UPKEEP: Final = 0.1
"""The shortest pause between rechecks, so a session read as expired cannot spin."""


class _ClosedError(Exception):
    """Unwind the connection, closing with `code` or dropping it when None."""

    def __init__(self, code: int | None) -> None:
        self.code = code
        super().__init__(code)


class _Writer:
    """The single path to the port, so concurrent frames never interleave a send."""

    __slots__ = ("_lock", "_port", "sending_since")

    def __init__(self, port: SocketPort) -> None:
        self._port = port
        self._lock = asyncio.Lock()
        self.sending_since: float | None = None

    async def send(self, text: str) -> None:
        """Send under the lock, dropping the connection when the peer is gone."""
        async with self._lock:
            self.sending_since = current_clock().now()
            try:
                await self._port.send(text)
            except OSError as exc:
                raise _ClosedError(None) from exc
            finally:
                self.sending_since = None

    def stalled(self, limit: float) -> bool:
        """Whether a send has been blocked by the peer for longer than `limit`."""
        since = self.sending_since
        return since is not None and current_clock().now() - since > limit

    async def close(self, code: int) -> None:
        """Close once the senders are done, ignoring a peer that already left."""
        async with self._lock:
            with suppress(OSError):
                await self._port.close(code)


class TopicSocket:
    """Serve one WebSocket the realtime topic protocol, from first frame to close.

    It knows no ASGI, so any server or gateway drives it through a `SocketPort`.
    """

    strikes: ClassVar[int] = 3
    _access: AccessCheck

    def __init__(
        self,
        port: SocketPort,
        handshake: Handshake,
        *,
        broker: BrokerBackend | None = None,
        heartbeat: float | None = None,
        server_clock: Callable[[], float] | None = None,
        tunnel: Tunnel | None = None,
        limits: SocketLimits | None = None,
    ) -> None:
        """Bind the connection to its port and session without touching the network.

        `server_clock` stamps the wall time of the frames and times nothing.
        """
        self.handshake = handshake
        self.connection_id = secrets.token_urlsafe(16)
        self.cursor: Mapping[str, Position | int] = MappingProxyType({})
        self._writer = _Writer(port)
        self._broker = broker
        self._heartbeat = heartbeat if heartbeat is not None else heartbeat_seconds()
        self._server_clock = server_clock if server_clock is not None else time.time
        self._transform: TopicTransform | None = None
        self._identify: Identifier | None = None
        self._view: View | None = None
        self._limits = limits if limits is not None else SocketLimits.configured()
        self._tunnel = tunnel if self._limits.tunnel is not None else None
        upstream = self._limits.upstream
        self._bucket = TokenBucket(upstream.rate, upstream.burst)
        self._strikes = 0
        self._events = 0
        self._threads = handler_pool.share()
        self._requests = 0
        self._topics: frozenset[str] = frozenset()
        self._pinged_at: float | None = None
        self._heard = False
        self._reports: set[asyncio.Task[None]] = set()
        self._ready = asyncio.Event()
        self._leaving = asyncio.Event()
        self._refusing = asyncio.Lock()
        self._refused = False
        self._retry = 0
        self._lifecycle = StreamLifecycle(self, "ws")

    async def serve(self, inbound: AsyncIterable[str | bytes]) -> None:
        """Run the connection until the client leaves or the protocol closes it.

        The presence a ticket asks for is left on every way out, a cancellation too.
        """
        reason = UnsubscribeReason.CANCELLED
        try:
            reason = await self._run(inbound)
        finally:
            await asyncio.gather(*self._reports)
            await self._lifecycle.aclose(reason)

    def going_away(self, retry: int) -> None:
        """Tell the client to reconnect in `retry` ms and close with 1001.

        The task serving it then unwinds, its presence left and its signals sent.
        """
        self._retry = retry
        self._leaving.set()

    async def _run(self, inbound: AsyncIterable[str | bytes]) -> UnsubscribeReason:
        """Serve the connection and return why its subscription, if any, ended."""
        codes: list[int | None] = []
        reasons: list[UnsubscribeReason] = []
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._read(inbound, group))
                group.create_task(self._watch(group))
                group.create_task(self._stay())
        except* _ClosedError as closed:
            codes.extend(
                error.code
                for error in closed.exceptions
                if isinstance(error, _ClosedError)
            )
            reasons.extend(_LEFT.get(code, UnsubscribeReason.SERVER) for code in codes)
        except* OUTAGES as outage:
            for error in outage.exceptions:
                log_outage(error)
            codes.append(Close.TRY_AGAIN)
            reasons.append(UnsubscribeReason.ERROR)
        except* Exception:
            logger.exception("Realtime WebSocket stream failed")
            codes.append(Close.INTERNAL)
            reasons.append(UnsubscribeReason.ERROR)
        code = codes[0] if codes else None
        if code is not None and None not in codes:
            if code == Close.TRY_AGAIN:
                await self._send_apart()
            await self._writer.close(code)
        return reasons[0] if reasons else UnsubscribeReason.SERVER

    async def _send_apart(self) -> None:
        """Name a random time to return, as an outage ends every socket at once.

        The watch over a peer that stopped reading ended, so the frame has a deadline.
        """
        with suppress(_ClosedError, TimeoutError):
            async with within(self._heartbeat):
                await self._writer.send(frames.busy(self._limits.connections.delay()))

    async def catch_up(
        self,
        subscription: AsyncIterator[Message | None],
        positions: Mapping[str, Position],
    ) -> None:
        """Replay what the client cursor missed before hello, nothing on a gap.

        Later messages wait in the subscription, passed so an override can read it.
        """
        cursors = frames.replayable(self.cursor)
        for message in await acatch_up(self._broker, cursors, positions):
            await self._granted()
            await self._writer.send(await self._frame_for(message))

    async def tick(self) -> None:
        """Send the heartbeat ping, on an idle subscription and to a silent peer."""
        await self._writer.send(frames.ping(self._now()))

    async def _read(
        self, inbound: AsyncIterable[str | bytes], group: asyncio.TaskGroup
    ) -> None:
        """Subscribe on the first frame, then dispatch every later one by type.

        Any frame answers an outstanding ping, so a busy client needs no pong.
        """
        stream = aiter(inbound)
        self._heard = True
        try:
            async with within(frames.SUB_TIMEOUT):
                first = await anext(stream, None)
        except TimeoutError:
            await self._fail(Close.PROTOCOL)
        if first is None:
            raise _ClosedError(None)
        frame = await self._parse(first)
        if not isinstance(frame, Subscribe):
            await self._fail(Close.PROTOCOL)
        group.create_task(self._deliver(frame, group))
        async for item in stream:
            self._heard = True
            self._pinged_at = None
            await self._dispatch(await self._parse(item), group)
        raise _ClosedError(None)

    async def _parse(self, item: str | bytes) -> frames.Inbound:
        try:
            if isinstance(item, str):
                return frames.parse(item)
            return frames.parse(None, item)
        except FrameError as exc:
            await self._fail(exc.code)

    async def _dispatch(self, frame: frames.Inbound, group: asyncio.TaskGroup) -> None:
        """Route one frame after the subscription, each one drawing a token first.

        An event or a request runs as its own task, so a slow one never stalls a pong.
        """
        admitted = await self._admit(frame)
        match frame:
            case Pong():
                return
            case Ping():
                if admitted:
                    await self._writer.send(frames.pong())
            case Up():
                if admitted:
                    group.create_task(self._up(frame))
                else:
                    await self._refuse_up(frame)
            case Request():
                if admitted:
                    group.create_task(self._request(frame))
                else:
                    await self._writer.send(frames.reply(frame.id, Refusal.LIMIT))
            case _:
                if admitted:
                    await self._writer.send(frames.error("unsupported"))

    async def _admit(self, frame: frames.Inbound) -> bool:
        """Draw a token for a frame, closing with 4429 after `strikes` refusals."""
        if self._bucket.take():
            self._strikes = 0
            return True
        self._strikes += 1
        if self._strikes >= self.strikes:
            if isinstance(frame, Up):
                self._report(frame, UpstreamError.LIMIT)
            await self._fail(Close.RATE_LIMITED)
        return False

    async def _refuse_up(self, frame: Up) -> None:
        if frame.id is not None:
            await self._writer.send(frames.ack(frame.id, UpstreamError.LIMIT))
        else:
            await self._writer.send(frames.error("limit"))
        self._report(frame, UpstreamError.LIMIT)

    def _report(self, frame: Up, reason: UpstreamError) -> None:
        """Send `upstream_rejected` in a task, so a slow receiver never stalls reading.

        `serve` awaits every report before it ends, a connection closed by 4429 too.
        """
        task = asyncio.create_task(self._rejected(frame, reason))
        self._reports.add(task)
        task.add_done_callback(self._reports.discard)

    async def _up(self, frame: Up) -> None:
        """Hand an event to its handler within the connection's concurrency, then ack.

        Past `CONCURRENCY` it is refused, a sync handler queues within `TIMEOUT`.
        """
        if self._events >= self._limits.upstream.concurrency:
            await self._refuse_up(frame)
            return
        self._events += 1
        with Lease(self._threads, self._free_event):
            error = await self._deliver_up(frame)
            if error is not None:
                await self._rejected(frame, error)
            if frame.id is not None:
                await self._writer.send(frames.ack(frame.id, error))

    def _free_event(self) -> None:
        self._events -= 1

    async def _deliver_up(self, frame: Up) -> UpstreamError | None:
        if frame.size > self._limits.upstream.max_bytes:
            return UpstreamError.TOO_BIG
        await self._ready.wait()
        if frame.topic not in self._topics:
            return UpstreamError.TOPIC
        verdict = await self._access.acheck()
        if verdict is Access.UNKNOWN:
            return UpstreamError.INTERNAL
        if verdict.refused:
            await self._rejected(frame, UpstreamError.DENIED)
            if frame.id is not None:
                await self._writer.send(frames.ack(frame.id, UpstreamError.DENIED))
            await self._fail(_CLOSE_CODES[verdict])
        upstream = Upstream(
            frame.topic,
            frame.name,
            frame.data,
            self._access.user,
            self.handshake.subject,
            self.connection_id,
        )
        delivered = await _bounded(
            self.handle(upstream),
            self._limits.upstream.timeout,
            timed_out=UpstreamError.TIMEOUT,
            failed=UpstreamError.INTERNAL,
            what=f"upstream handler for {frame.name!r}",
        )
        if isinstance(delivered, UpstreamError):
            return delivered
        return None if delivered else UpstreamError.UNKNOWN

    async def _rejected(self, frame: Up, reason: UpstreamError) -> None:
        await arejected(
            type(self),
            topic=frame.topic,
            name=frame.name,
            reason=reason,
            connection=self.connection_id,
            subject=self.handshake.subject,
        )

    async def handle(self, upstream: Upstream) -> bool:
        """Route one granted event, to its `@realtime.on` handler by default.

        False means nothing serves the event, and the client gets `unknown`.
        """
        return await dispatch_upstream(upstream)

    async def _request(self, frame: Request) -> None:
        """Run a tunneled request within the connection's concurrency and timeout.

        The access recheck runs first, a refusal closing the socket. Under a grant no
        store confirmed the request does not run, and HTTP asks for access anew.
        """
        limits, tunnel = self._limits.tunnel, self._tunnel
        if limits is None or tunnel is None:
            await self._writer.send(frames.reply(frame.id, Refusal.DISABLED))
            return
        if self._requests >= limits.concurrency:
            await self._writer.send(frames.reply(frame.id, Refusal.LIMIT))
            return
        self._requests += 1
        try:
            await self._ready.wait()
            answer: Reply | Refusal = Refusal.UNCHECKED
            if await self._grant() is not Access.UNKNOWN:
                answer = await self._tunneled(tunnel, frame, limits)
            await self._writer.send(frames.reply(frame.id, answer))
        finally:
            self._requests -= 1

    async def _tunneled(
        self, tunnel: Tunnel, frame: Request, limits: TunnelLimits
    ) -> Reply | Refusal:
        return await _bounded(
            tunnel(frame, connection=self.connection_id),
            limits.timeout,
            timed_out=Refusal.TIMEOUT,
            failed=Refusal.INTERNAL,
            what=f"tunnel request to {frame.path}",
        )

    async def _deliver(self, frame: Subscribe, group: asyncio.TaskGroup) -> None:
        """Stream the granted topics in the subscribe, join, catch up, hello order.

        The join follows the positions, so its snapshot lands past the hello cursor.
        """
        claims = await self._subscribe(frame)
        await self._grant()
        self._ready.set()
        broker = self._broker
        if broker is None:
            broker = self._broker = await current_broker()
        async with broker.asubscribe(
            claims.topics, timeout=self._heartbeat
        ) as subscription:
            await self._lifecycle.aopen(
                claims.topics, subject=self.handshake.subject, user=self.handshake.user
            )
            positions = await broker.apositions(claims.topics)
            attendance = await self.attend(broker, claims)
            async with aattending(attendance, subscription, refresh=False) as stream:
                group.create_task(self._upkeep(attendance))
                await self.catch_up(subscription, positions)
                await self._writer.send(
                    frames.hello(
                        claims.topics,
                        positions,
                        heartbeat=self._heartbeat,
                        server_time=self._now(),
                        limits=self._hello_limits(),
                        connection=self.connection_id,
                    )
                )
                if attendance is not None:
                    await self._snapshots(attendance, claims.topics)
                async for item in stream:
                    await self._granted()
                    if item is None:
                        if self._pinged_at is None:
                            self._pinged_at = current_clock().now()
                        await self.tick()
                    else:
                        await self._writer.send(await self._frame_for(item))
        await self._lifecycle.aclose(UnsubscribeReason.SERVER)
        raise _ClosedError(Close.TRY_AGAIN)

    def _hello_limits(self) -> dict[str, object]:
        """Return the limits hello tells the client, those of the tunnel only when on.

        `reconnect` parts the returns of clients the server had no time to warn.
        """
        limits: dict[str, object] = {
            "reconnect": self._limits.connections.pause,
            "upstream": {
                "frame": self._limits.upstream.max_bytes,
                "timeout": self._limits.upstream.timeout,
            },
        }
        tunnel, settings = self._tunnel, self._limits.tunnel
        if tunnel is not None and settings is not None:
            hints = tunnel.hints()
            limits["tunnel"] = {
                "timeout": settings.timeout,
                "frame": frames.MAX_INBOUND_BYTES,
                "headers": sorted(hints.headers),
                "prefixes": list(hints.prefixes),
                "csrf": hints.csrf,
                "repeats": hints.repeats,
            }
        return limits

    async def attend(
        self, broker: BrokerBackend, claims: TicketClaims
    ) -> Attendance | None:
        """Return the attendance the ticket asks for on its topics, None without.

        An override returns another `Attendance`, a subclass with its own TTL too.
        """
        if claims.presence is False:
            return None
        return await aattend(
            broker,
            claims.topics,
            self._identify,
            self.handshake.user,
            heartbeat=self._heartbeat,
            connection=self.connection_id,
            subject=self.handshake.subject,
        )

    async def _snapshots(self, attendance: Attendance, topics: tuple[str, ...]) -> None:
        """Send each topic's current presence right after hello, unnumbered."""
        identified = self._identify is not None
        for topic in topics:
            snapshot = await attendance.broker.apresence(topic)
            message = subscriber_snapshot(
                topic, snapshot, identified=identified, now=self._server_clock()
            )
            backend = partial_backend_manager.get()
            await self._writer.send(
                frames.patches(message, backend, server_time=self._now())
            )

    async def _subscribe(self, frame: Subscribe) -> TicketClaims:
        """Verify the ticket for the handshake session and build its access check."""
        try:
            claims = verify_ticket(frame.ticket, self.handshake.credential)
            transform, authorizer = resolve_claims(claims)
            identify = resolve_identify(claims)
        except InvalidTicketError:
            await self._fail(Close.SESSION)
        self.cursor = frame.cursor
        self._transform = transform
        self._identify = None if identify is None else Identifier.of(identify)
        self._view = None
        self._access = self.access_check(claims, authorizer)
        self._access.bind()
        self._topics = frozenset(claims.topics)
        return claims

    def access_check(
        self, claims: TicketClaims, authorizer: "TopicAuthorizer | None"
    ) -> AccessCheck:
        """Build the throttled recheck of the ticket, once per heartbeat by default.

        An override may recheck more often, before every `up` event too.
        """
        return SocketAccessCheck(
            claims.topics,
            authorizer=authorizer,
            session_key=self.handshake.credential,
            user=self.handshake.user,
            interval=self._heartbeat,
            expires_at=self.handshake.expires_at,
        )

    async def _grant(self) -> Access:
        """Recheck access now if it is due, closing once it was revoked."""
        verdict = await self._access.acheck()
        if verdict.refused:
            await self._fail(_CLOSE_CODES[verdict])
        return verdict

    async def _granted(self) -> None:
        """Close once access was revoked, rechecking here only when the timer is late.

        The upkeep timer rechecks as access falls due, so a frame reads the verdict.
        """
        if self._access.due or self._access.verdict.refused:
            await self._grant()

    async def _frame_for(self, message: Message) -> str:
        """Return the frame of one message, shared with every subscriber of its view.

        A subscriber outside identify mode gets presence events without their members.
        """
        backend = partial_backend_manager.get()
        view = self._view
        if view is None or view.backend is not backend:
            identified = self._identify is not None
            view = self._view = View(backend, self._transform, identified)
        frame = await outbox().frame(message, view, self._now)
        return frame.text(self._now())

    async def _upkeep(self, attendance: Attendance | None) -> None:
        """Recheck access as it falls due and touch presence once a heartbeat.

        Both run here, apart from delivery, so neither ever holds back a frame.
        """
        while True:
            await pause(max(self._access.due_in(), _MIN_UPKEEP))
            await self._grant()
            if attendance is not None and attendance.due:
                await attendance.atouch()

    async def _stay(self) -> None:
        """Wait for `going_away`, then send the reconnect hint and close with 1001."""
        await self._leaving.wait()
        await self._writer.send(frames.going_away(self._retry))
        raise _ClosedError(Close.GOING_AWAY)

    async def _watch(self, group: asyncio.TaskGroup) -> None:
        """Drop a peer that stopped reading for a heartbeat or answering for two.

        A peer silent for a whole heartbeat gets a ping however busy the topic is.
        """
        while True:
            await pause(self._heartbeat)
            if self._writer.stalled(self._heartbeat):
                logger.info("Realtime WebSocket dropped a client that stopped reading")
                raise _ClosedError(None)
            pinged = self._pinged_at
            now = current_clock().now()
            if pinged is not None and now - pinged > 2 * self._heartbeat:
                logger.info(
                    "Realtime WebSocket dropped a client that stopped answering"
                )
                raise _ClosedError(None)
            if pinged is None and not self._heard:
                self._pinged_at = now
                group.create_task(self.tick())
            self._heard = False

    async def _fail(self, code: Close) -> NoReturn:
        """Send the error frame a close code carries, then close with it.

        The tasks that notice one revocation together tell the client about it once.
        """
        reason = _REASONS.get(code)
        async with self._refusing:
            if reason is not None and not self._refused:
                self._refused = True
                await self._writer.send(frames.error(reason))
        raise _ClosedError(code)

    def _now(self) -> int:
        return int(self._server_clock() * 1000)


async def _bounded[T, E](
    call: Awaitable[T], limit: float, *, timed_out: E, failed: E, what: str
) -> T | E:
    """Await a handler within `limit` seconds, returning the outcome of a failure.

    Only an expired deadline is a timeout, a `TimeoutError` the handler raised fails.
    """
    try:
        async with within(limit):
            try:
                return await call
            except Exception:
                logger.exception("Realtime %s failed", what)
                return failed
    except TimeoutError:
        logger.warning("Realtime %s timed out", what)
        return timed_out


__all__ = ["Handshake", "SocketPort", "TopicSocket"]
