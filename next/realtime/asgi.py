"""The ASGI WebSocket endpoint that serves the realtime topic protocol."""

import asyncio
import logging
import secrets
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from typing import Self
from urllib.parse import urlsplit

from asgiref.typing import (
    ASGI3Application,
    ASGIReceiveCallable,
    ASGIReceiveEvent,
    ASGISendCallable,
    ASGISendEvent,
    LifespanScope,
    LifespanShutdownCompleteEvent,
    LifespanShutdownFailedEvent,
    Scope,
    WebSocketScope,
)
from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.core.handlers.asgi import ASGIHandler, ASGIRequest, get_script_prefix
from django.http import HttpRequest, HttpResponse, parse_cookie
from django.http.request import split_domain_port
from django.middleware.csrf import CsrfViewMiddleware
from django.utils.http import is_same_domain

from next.caches import SETTINGS, memo

from . import frames
from .deployment import tunnel_origin_messages, websocket_deployment_messages
from .frames import Close
from .limits import ConnectionLimits, SocketLimits, TokenBucket, heartbeat_seconds
from .manager import broker_manager
from .socket import Handshake, SocketPort, TopicSocket
from .tickets import websocket_path
from .transports import announce_websocket
from .tunnel import DjangoTunnel, Tunnel, cookie_header, drain, scope_headers


logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Origins:
    """Origins in the `CSRF_TRUSTED_ORIGINS` format, exact or with a `*.` subdomain."""

    exact: frozenset[str]
    subdomains: Mapping[str, Sequence[str]]

    @classmethod
    def parse(cls, origins: Iterable[str]) -> Self:
        """Split an explicit allowlist the way Django splits `CSRF_TRUSTED_ORIGINS`.

        Django reads only its setting, so an allowlist of the app needs its own split.
        """
        exact: set[str] = set()
        subdomains: defaultdict[str, list[str]] = defaultdict(list)
        for origin in origins:
            if "*" in origin:
                parsed = urlsplit(origin)
                subdomains[parsed.scheme].append(parsed.netloc.lstrip("*"))
            else:
                exact.add(origin)
        return cls(
            frozenset(exact), {key: tuple(value) for key, value in subdomains.items()}
        )

    def __contains__(self, origin: object) -> bool:
        """Whether an Origin header matches one of the entries."""
        if not isinstance(origin, str):
            return False
        if origin in self.exact:
            return True
        try:
            parsed = urlsplit(origin)
        except ValueError:
            return False
        return any(
            is_same_domain(parsed.netloc, host)
            for host in self.subdomains.get(parsed.scheme, ())
        )


def _explicit_origins(origins: Sequence[str]) -> _Origins:
    """Validate an explicit allowlist so a typo fails at startup, not per socket."""
    if isinstance(origins, str):
        msg = "WebSocket origins must be a list like ['https://example.com']."
        raise TypeError(msg)
    if not origins:
        msg = "Name at least one WebSocket origin or omit origins for the default."
        raise ValueError(msg)
    for origin in origins:
        try:
            parsed = urlsplit(origin)
        except ValueError as exc:
            msg = f"WebSocket origin {origin!r} is not a valid URL."
            raise ValueError(msg) from exc
        if not parsed.scheme or not parsed.netloc:
            msg = f"WebSocket origin {origin!r} needs a scheme and a host."
            raise ValueError(msg)
    return _Origins.parse(origins)


@memo(SETTINGS)
def _trusted_origins() -> _Origins:
    """Return `CSRF_TRUSTED_ORIGINS` as Django's CSRF middleware splits it."""
    middleware = CsrfViewMiddleware(lambda _request: HttpResponse())
    return _Origins(
        frozenset(middleware.allowed_origins_exact),
        middleware.allowed_origin_subdomains,
    )


def _origin(scope: WebSocketScope) -> str | None:
    """Return the Origin header, joined the way Django joins a repeated header."""
    return ",".join(scope_headers(scope, b"origin")) or None


def _request(scope: WebSocketScope) -> ASGIRequest:
    """Return the request of a GET over the handshake scope, as Django builds one.

    The cookie headers arrive joined, which Django 5.2 does not do on its own.
    """
    secure = scope.get("scheme") in {"wss", "https"}
    headers = [
        (name, value) for name, value in scope.get("headers", ()) if name != b"cookie"
    ]
    cookies = cookie_header(scope)
    if cookies:
        headers.append((b"cookie", cookies.encode("latin1")))
    request = {
        **scope,
        "type": "http",
        "method": "GET",
        "scheme": "https" if secure else "http",
        "headers": headers,
    }
    return ASGIRequest(request, BytesIO())


def _same_origin(origin: str, request: HttpRequest) -> bool:
    """Whether the Origin is this site's scheme and validated Host, as CSRF checks it.

    Behind a TLS proxy the scheme comes from `SECURE_PROXY_SSL_HEADER`, as for CSRF.
    """
    try:
        host = request.get_host()
    except DisallowedHost:
        return False
    return origin == f"{'https' if request.is_secure() else 'http'}://{host}"


class _Port:
    """The `SocketPort` over an accepted ASGI WebSocket."""

    __slots__ = ("_closed", "_send")

    def __init__(self, send: ASGISendCallable) -> None:
        self._send = send
        self._closed = False

    async def send(self, text: str) -> None:
        """Send one text frame, raising `OSError` once the peer is gone."""
        await self._send({"type": "websocket.send", "bytes": None, "text": text})

    async def close(self, code: int) -> None:
        """Close once, ignoring a peer that already left."""
        if self._closed:
            return
        self._closed = True
        with suppress(OSError):
            await self._send({"type": "websocket.close", "code": code, "reason": None})


class _Inbound:
    """The client's frames, ending when the server reports the disconnect."""

    __slots__ = ("_receive",)

    def __init__(self, receive: ASGIReceiveCallable) -> None:
        self._receive = receive

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> str | bytes:
        message = await self._receive()
        if message["type"] != "websocket.receive":
            raise StopAsyncIteration
        text = message.get("text")
        if text is not None:
            return text
        return message.get("bytes") or b""


async def _refuse(
    receive: ASGIReceiveCallable,
    send: ASGISendCallable,
    pending: ASGIReceiveEvent | None = None,
) -> None:
    """Answer the handshake with a close, which the server turns into HTTP 403."""
    message = pending if pending is not None else await receive()
    if message["type"] == "websocket.connect":
        await send({"type": "websocket.close", "code": 1000, "reason": None})


class WebSocketApp:
    """ASGI WebSocket endpoint that serves the realtime topic protocol.

    Creating one marks this process as serving `ws`, it serves one event loop.
    """

    def __init__(
        self,
        *,
        origins: Sequence[str] | None = None,
        http_app: ASGI3Application | None = None,
    ) -> None:
        """Take an Origin allowlist and the app tunneled requests run through.

        Without `http_app` the app `application()` serves is adopted through `bind`.
        """
        self._origins = _explicit_origins(origins) if origins is not None else None
        self._http_app = http_app
        self.limits = SocketLimits.configured()
        self.connections = ConnectionLimits.configured()
        self._handshakes = TokenBucket(self.connections.rate, self.connections.burst)
        self._admitted = 0
        self._live: dict[TopicSocket, asyncio.Task[None]] = {}
        self._closing = False
        announce_websocket()
        messages = websocket_deployment_messages()
        if origins is not None and self.limits.tunnel is not None:
            messages.extend(tunnel_origin_messages(_untrusted(origins)))
        for message in messages:
            hint = f" {message.hint}" if message.hint else ""
            logger.warning("(%s) %s%s", message.id, message.msg, hint)

    def allow_origin(self, origin: str | None, scope: WebSocketScope) -> bool:
        """Accept the scheme and validated Host or `CSRF_TRUSTED_ORIGINS`, like CSRF.

        A missing Origin is refused, since only browsers carry ambient cookies.
        """
        if origin is None:
            return False
        if self._origins is not None:
            return origin in self._origins
        if _same_origin(origin, _request(scope)):
            return True
        return origin in _trusted_origins()

    async def authenticate(self, scope: WebSocketScope) -> Handshake | None:
        """Load what the ticket binding reads from the cookies, or None without it."""
        return await Handshake.from_cookies(parse_cookie(cookie_header(scope)))

    def bind(self, http_app: ASGI3Application) -> None:
        """Adopt the app `application()` serves, unless one was given explicitly."""
        if self._http_app is None:
            self._http_app = http_app

    def tunnel(self, scope: WebSocketScope) -> Tunnel | None:
        """Build the request tunnel of a connection, None without an app or setting."""
        limits = self.limits.tunnel
        if self._http_app is None or limits is None:
            return None
        return DjangoTunnel(self._http_app, scope, limits)

    def topic_socket(
        self, port: SocketPort, handshake: Handshake, scope: WebSocketScope
    ) -> TopicSocket:
        """Build the connection a subclass may swap for its own `TopicSocket`.

        An override passes `tunnel=` and `limits=` on, or the socket runs no requests.
        """
        return TopicSocket(
            port, handshake, tunnel=self.tunnel(scope), limits=self.limits
        )

    @property
    def live(self) -> int:
        """Return how many sockets this app serves now, the unauthenticated included."""
        return self._admitted

    async def __call__(
        self, scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        """Check the Origin and the admission, accept, authenticate and serve.

        Admission runs before the session is read, so a flood costs no store read.
        """
        if scope["type"] != "websocket":
            msg = f"WebSocketApp serves WebSocket connections, not {scope['type']}."
            raise ValueError(msg)
        message = await receive()
        if message["type"] != "websocket.connect":
            return
        if not self.allow_origin(_origin(scope), scope):
            await send({"type": "websocket.close", "code": 1000, "reason": None})
            return
        await send({"type": "websocket.accept", "subprotocol": None, "headers": []})
        port = _Port(send)
        refusal = self._refusal()
        if refusal is not None:
            frame, code = refusal
            with suppress(OSError):
                await port.send(frame)
            await port.close(code)
            return
        self._admitted += 1
        try:
            await self._serve(scope, receive, port)
        finally:
            self._admitted -= 1

    def _refusal(self) -> tuple[str, Close] | None:
        """Return the frame and code that turn a handshake away, None to admit it."""
        if self._closing:
            return frames.going_away(self._retry()), Close.GOING_AWAY
        cap = self.connections.cap
        if (cap is not None and self._admitted >= cap) or not self._handshakes.take():
            return frames.busy(self._retry()), Close.TRY_AGAIN
        return None

    def _retry(self) -> int:
        """Return a random reconnect delay in milliseconds, up to `RECONNECT`."""
        return 1 + secrets.randbelow(max(1, int(self.connections.reconnect * 1000)))

    async def _serve(
        self, scope: WebSocketScope, receive: ASGIReceiveCallable, port: "_Port"
    ) -> None:
        """Authenticate an admitted socket and serve it, tracked until it ends."""
        try:
            handshake = await self.authenticate(scope)
        except Exception:
            logger.exception("Realtime WebSocket authentication failed")
            await port.close(Close.INTERNAL)
            return
        if handshake is None:
            with suppress(OSError):
                await port.send(frames.error("auth"))
            await port.close(Close.SESSION)
            return
        socket = self.topic_socket(port, handshake, scope)
        serving = asyncio.ensure_future(socket.serve(_Inbound(receive)))
        self._live[socket] = serving
        try:
            await _settled(serving)
        finally:
            del self._live[socket]

    async def shutdown(self) -> None:
        """Send every live socket away with 1001 and its own random reconnect delay.

        Handshakes are refused, a socket past two heartbeats is cancelled and awaited.
        """
        self._closing = True
        serving = dict(self._live)
        if not serving:
            return
        for socket in serving:
            socket.going_away(self._retry())
        grace = 2 * heartbeat_seconds()
        _done, stuck = await asyncio.wait(serving.values(), timeout=grace)
        for task in stuck:
            task.cancel()
        if stuck:
            await asyncio.wait(stuck, timeout=grace)


async def _settled(serving: "asyncio.Task[None]") -> None:
    """Wait for a socket's task, cancelling it with the caller, and re-raise its error.

    A task the shutdown cancelled ends its connection without an error.
    """
    try:
        await asyncio.wait((serving,))
    except asyncio.CancelledError:
        serving.cancel()
        await asyncio.wait((serving,))
        raise
    if not serving.cancelled():
        serving.result()


class _Application:
    """Route HTTP to the project's app and the realtime path to the WebSocket app."""

    __slots__ = ("http_app", "websocket")

    def __init__(self, http_app: ASGI3Application, websocket: WebSocketApp) -> None:
        self.http_app = http_app
        self.websocket = websocket

    async def __call__(
        self, scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        """Dispatch one connection by its scope type."""
        if scope["type"] == "http":
            await self.http_app(scope, receive, send)
        elif scope["type"] == "websocket":
            if _path_info(scope) == websocket_path():
                await self.websocket(scope, receive, send)
            elif type(self.http_app) is ASGIHandler:
                await _refuse(receive, send)
            else:
                await self._foreign_socket(scope, receive, send)
        else:
            await self._lifespan(scope, receive, send)

    async def _foreign_socket(
        self,
        scope: WebSocketScope,
        receive: ASGIReceiveCallable,
        send: ASGISendCallable,
    ) -> None:
        """Pass another WebSocket path to the app, refused if it fails before a send.

        Django under a middleware raises on the scope, so it is refused as without one.
        """
        pending: ASGIReceiveEvent | None = None
        sent = False

        async def receiving() -> ASGIReceiveEvent:
            nonlocal pending
            pending = await receive()
            return pending

        async def sending(message: ASGISendEvent) -> None:
            nonlocal sent
            sent = True
            await send(message)

        try:
            await self.http_app(scope, receiving, sending)
        except Exception:
            if sent:
                raise
            logger.debug(
                "The HTTP app rejected the WebSocket at %s",
                scope["path"],
                exc_info=True,
            )
            await _refuse(receive, send, pending)

    async def _lifespan(
        self, scope: LifespanScope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        """Pass lifespan to an app that speaks it, else answer it, closing the broker.

        An app that fails or sends nothing rejects it, as plain Django is known to.
        """
        if type(self.http_app) is ASGIHandler:
            await _answer_lifespan(receive, send, None, self.websocket)
            return
        pending: ASGIReceiveEvent | None = None
        answered = False

        async def receiving() -> ASGIReceiveEvent:
            nonlocal pending
            pending = await receive()
            return pending

        async def sending(message: ASGISendEvent) -> None:
            nonlocal answered
            answered = True
            if message["type"] == "lifespan.shutdown.complete":
                message = await _shut_down(self.websocket)
            await send(message)

        try:
            await self.http_app(scope, receiving, sending)
        except Exception:
            if answered:
                raise
            logger.debug("The HTTP app rejected lifespan", exc_info=True)
        if not answered:
            await _answer_lifespan(receive, send, pending, self.websocket)


async def _answer_lifespan(
    receive: ASGIReceiveCallable,
    send: ASGISendCallable,
    pending: ASGIReceiveEvent | None,
    websocket: WebSocketApp,
) -> None:
    """Complete startup at once and shut the realtime side down on shutdown."""
    message = pending if pending is not None else await receive()
    while message["type"] != "lifespan.shutdown":
        await send({"type": "lifespan.startup.complete"})
        message = await receive()
    await send(await _shut_down(websocket))


async def _shut_down(
    websocket: WebSocketApp,
) -> LifespanShutdownCompleteEvent | LifespanShutdownFailedEvent:
    """Send the sockets away, drain the tunneled apps, close the broker, report."""
    await websocket.shutdown()
    await drain()
    try:
        await broker_manager.aclose()
    except Exception:
        logger.exception("Realtime broker failed to close on shutdown")
        return {"type": "lifespan.shutdown.failed", "message": "Broker close failed."}
    return {"type": "lifespan.shutdown.complete"}


def _untrusted(origins: Sequence[str]) -> list[str]:
    """Return the origins CSRF may refuse, outside `CSRF_TRUSTED_ORIGINS` and the hosts.

    CSRF matches the request host exactly, so only a host named in full counts.
    """
    trusted = _trusted_origins()
    hosts = {
        host.lower()
        for host in settings.ALLOWED_HOSTS
        if host != "*" and not host.startswith(".")
    }
    return [
        origin
        for origin in origins
        if origin not in trusted
        and split_domain_port(urlsplit(origin).netloc)[0] not in hosts
    ]


def _path_info(scope: WebSocketScope) -> str:
    """Return the path below the script prefix, the way Django's ASGI request does."""
    path = scope["path"]
    script_name = get_script_prefix(scope).rstrip("/")
    if script_name and (path.startswith(f"{script_name}/") or path == script_name):
        return path[len(script_name) :]
    return path


def application(
    http_app: ASGI3Application, *, websocket: WebSocketApp | None = None
) -> ASGI3Application:
    """Serve `http_app` and the realtime WebSocket at `REALTIME['WS_PATH']`.

    The socket tunnels requests through the same `http_app`, all its wrappers included.
    """
    socket = websocket if websocket is not None else WebSocketApp()
    socket.bind(http_app)
    return _Application(http_app, socket)


__all__ = ["WebSocketApp", "application"]
