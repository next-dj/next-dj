import asyncio
import logging
from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from asgiref.typing import ASGIReceiveCallable, ASGISendCallable, Scope
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler
from django.core.handlers.asgi import ASGIHandler, ASGIRequest
from django.core.handlers.wsgi import get_script_name
from django.test import RequestFactory, override_settings
from django.urls import clear_script_prefix, set_script_prefix

from next.realtime import WebSocketApp, application, asgi, transports
from next.realtime.frames import Close
from next.realtime.socket import Handshake, TopicSocket
from next.testing.realtime import (
    SocketTicket,
    WebSocketCommunicator,
    issue_socket_ticket,
    override_websocket_mount,
)
from tests.support.logs import messages
from tests.support.realtime import (
    ROOM_AUTHORIZER_REF,
    signed_in_session,
    websocket_scope,
)
from tests.support.waits import QUIET


_ORIGIN = (b"origin", b"http://testserver")
_HOST = (b"host", b"testserver")


@pytest.fixture(autouse=True)
def unmounted() -> Iterator[None]:
    with override_websocket_mount():
        yield


@pytest.fixture()
def ticket(transactional_db: None) -> SocketTicket:
    session = SessionStore()
    session.create()
    return issue_socket_ticket(
        ("room:42",), authorizer_ref=ROOM_AUTHORIZER_REF, session=session
    )


async def _http_ok(
    scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    await send(
        {"type": "http.response.start", "status": 204, "headers": [], "trailers": False}
    )
    await send({"type": "http.response.body", "body": b"", "more_body": False})


def test_creating_the_app_announces_the_websocket() -> None:
    assert transports.active_transports() == ("sse",)
    WebSocketApp()
    assert transports.active_transports() == ("ws", "sse")


def test_creating_the_app_logs_deployment_warnings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = "django.contrib.sessions.backends.signed_cookies"
    with (
        override_settings(MIDDLEWARE=[], SESSION_ENGINE=engine),
        caplog.at_level(logging.WARNING, logger="next.realtime"),
    ):
        WebSocketApp()
    warned = messages(caplog, "next.realtime.asgi")
    assert warned[0].startswith("(next.realtime.W001) WebSocket tickets require")
    assert warned[1].startswith(
        "(next.realtime.W002) WebSocket tickets are bound to the"
    )
    assert "next.realtime.SignedCookieBinding" in warned[1]


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        ("http://testserver", True),
        ("https://testserver", False),
        ("HTTP://TESTSERVER", False),
        ("http://testserver:8000", False),
        ("http://evil.example", False),
        ("null", False),
        ("http://[broken", False),
        (None, False),
    ],
)
def test_default_origin_matches_the_validated_host(
    origin: str | None, *, allowed: bool
) -> None:
    app = WebSocketApp()
    assert app.allow_origin(origin, websocket_scope([_HOST])) is allowed


@pytest.mark.parametrize(
    ("origin", "allowed"), [("https://testserver", True), ("http://testserver", False)]
)
def test_default_origin_on_a_secure_socket_requires_https(
    origin: str, *, allowed: bool
) -> None:
    scope = websocket_scope([_HOST], scheme="wss")
    assert WebSocketApp().allow_origin(origin, scope) is allowed


@override_settings(SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"))
@pytest.mark.parametrize(
    ("proto", "origin", "allowed"),
    [
        (b"https", "https://testserver", True),
        (b"https", "http://testserver", False),
        (b"http", "https://testserver", False),
    ],
)
def test_default_origin_takes_the_scheme_from_the_proxy_header(
    proto: bytes, origin: str, *, allowed: bool
) -> None:
    scope = websocket_scope([_HOST, (b"x-forwarded-proto", proto)])
    assert WebSocketApp().allow_origin(origin, scope) is allowed


def test_default_origin_refuses_a_host_outside_allowed_hosts() -> None:
    app = WebSocketApp()
    scope = websocket_scope([(b"host", b"evil.example")])
    assert app.allow_origin("http://evil.example", scope) is False


@override_settings(ALLOWED_HOSTS=[".example.com"])
@pytest.mark.parametrize(
    ("host", "origin", "allowed"),
    [
        (b"example.com", "https://example.com", True),
        (b"deep.app.example.com", "https://deep.app.example.com", True),
        (b"app.example.com", "https://other.example.com", False),
        (b"badexample.com", "https://badexample.com", False),
    ],
)
def test_default_origin_honours_a_leading_dot_allowed_host(
    host: bytes, origin: str, *, allowed: bool
) -> None:
    scope = websocket_scope([(b"host", host)], scheme="wss")
    assert WebSocketApp().allow_origin(origin, scope) is allowed


def test_default_origin_falls_back_to_the_server_address() -> None:
    app = WebSocketApp()
    assert app.allow_origin("http://testserver", websocket_scope([])) is True
    with override_settings(ALLOWED_HOSTS=["unknown"]):
        assert (
            app.allow_origin("http://unknown:0", websocket_scope([], server=None))
            is True
        )


@override_settings(USE_X_FORWARDED_HOST=True, ALLOWED_HOSTS=["public.example"])
def test_default_origin_follows_a_forwarded_host() -> None:
    app = WebSocketApp()
    scope = websocket_scope(
        [(b"host", b"internal"), (b"x-forwarded-host", b"public.example")]
    )
    assert app.allow_origin("http://public.example", scope) is True


@override_settings(
    CSRF_TRUSTED_ORIGINS=["https://app.example", "https://*.example.org"]
)
@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        ("https://app.example", True),
        ("http://app.example", False),
        ("https://shop.example.org", True),
        ("https://example.org", True),
        ("http://shop.example.org", False),
        ("https://[broken", False),
    ],
)
def test_default_origin_accepts_csrf_trusted_origins(
    origin: str, *, allowed: bool
) -> None:
    app = WebSocketApp()
    assert app.allow_origin(origin, websocket_scope([_HOST])) is allowed


def test_default_origin_rereads_csrf_trusted_origins_after_a_change() -> None:
    app = WebSocketApp()
    scope = websocket_scope([_HOST])
    with override_settings(CSRF_TRUSTED_ORIGINS=["https://one.example"]):
        assert app.allow_origin("https://one.example", scope) is True
    with override_settings(CSRF_TRUSTED_ORIGINS=["https://two.example"]):
        assert app.allow_origin("https://one.example", scope) is False


def test_explicit_origins_replace_the_default() -> None:
    app = WebSocketApp(origins=["https://app.example", "https://*.example.org"])
    scope = websocket_scope([_HOST])
    assert app.allow_origin("https://app.example", scope) is True
    assert app.allow_origin("https://a.example.org", scope) is True
    assert app.allow_origin("http://testserver", scope) is False


@pytest.mark.parametrize(
    ("origins", "error"),
    [
        ("https://app.example", TypeError),
        ([], ValueError),
        ((), ValueError),
        (["app.example"], ValueError),
        (["https://"], ValueError),
        (["https://[broken"], ValueError),
    ],
)
def test_explicit_origins_reject_unusable_entries(
    origins: object, error: type[Exception]
) -> None:
    with pytest.raises(error):
        WebSocketApp(origins=origins)


def test_origins_reject_a_non_string_value() -> None:
    assert 5 not in asgi._Origins.parse(["https://app.example"])


def test_request_meta_mirrors_django_header_naming() -> None:
    scope = websocket_scope(
        [
            (b"cookie", b"a=1; "),
            (b"cookie", b"b=2"),
            (b"x_spoof", b"1"),
            (b"accept", b"x"),
            (b"accept", b"y"),
        ],
        client=("203.0.113.5", 4321),
    )
    request = asgi._request(scope)
    meta = request.META
    assert isinstance(request, ASGIRequest)
    assert (request.method, request.scheme) == ("GET", "http")
    assert meta["HTTP_COOKIE"] == "a=1; b=2"
    assert meta["HTTP_ACCEPT"] == "x,y"
    assert "HTTP_X_SPOOF" not in meta
    assert meta["SERVER_PORT"] == "80"
    assert meta["REMOTE_ADDR"] == "203.0.113.5"


def test_request_of_a_secure_socket_reads_as_https() -> None:
    request = asgi._request(websocket_scope([_HOST], scheme="wss"))
    assert (request.scheme, request.is_secure()) == ("https", True)


@pytest.mark.django_db(transaction=True)
def test_authenticate_loads_the_session_named_by_the_cookie(
    ticket: SocketTicket,
) -> None:
    app = WebSocketApp()
    scope = websocket_scope([(b"cookie", b"other=1"), ticket.cookie])
    handshake = asyncio.run(app.authenticate(scope))
    assert handshake is not None
    assert handshake.credential == ticket.credential
    assert handshake.user.is_authenticated is False
    assert handshake.expires_at is not None


@pytest.mark.django_db(transaction=True)
def test_authenticate_loads_the_logged_in_user_read_only() -> None:
    user, session = signed_in_session("ada")
    key = session.session_key
    stored = dict(SessionStore(key).load())
    with override_settings(
        SECRET_KEY="rotated",
        SECRET_KEY_FALLBACKS=["test-secret-key-not-for-production"],
    ):
        handshake = asyncio.run(
            WebSocketApp().authenticate(
                websocket_scope([(b"cookie", f"sessionid={key}".encode())])
            )
        )
    assert handshake is not None
    assert handshake.user.pk == user.pk
    assert SessionStore(key).exists(key)
    assert dict(SessionStore(key).load()) == stored


@pytest.mark.parametrize("cookie", [None, b"sessionid=", b"other=1"])
def test_authenticate_without_a_session_cookie_returns_none(
    cookie: bytes | None,
) -> None:
    headers = [] if cookie is None else [(b"cookie", cookie)]
    assert asyncio.run(WebSocketApp().authenticate(websocket_scope(headers))) is None


@pytest.mark.django_db(transaction=True)
def test_authenticate_refuses_a_missing_or_expired_session() -> None:
    app = WebSocketApp()
    missing = websocket_scope(
        [(b"cookie", b"sessionid=abcdefghijklmnopqrstuvwxyz012345")]
    )
    assert asyncio.run(app.authenticate(missing)) is None
    expired = SessionStore()
    expired.set_expiry(-10)
    expired.create()
    scope = websocket_scope([(b"cookie", f"sessionid={expired.session_key}".encode())])
    assert asyncio.run(app.authenticate(scope)) is None


@pytest.mark.django_db(transaction=True)
def test_authenticate_refuses_a_session_its_store_has_expired() -> None:
    session = SessionStore()
    session.create()
    key = session.session_key
    SessionStore.get_model_class().objects.filter(session_key=key).update(
        expire_date=session.get_expiry_date() - timedelta(days=60)
    )
    scope = websocket_scope([(b"cookie", f"sessionid={key}".encode())])
    assert asyncio.run(WebSocketApp().authenticate(scope)) is None


def test_topic_socket_builds_the_default_connection() -> None:
    handshake = Handshake("key", object(), None)
    socket = WebSocketApp().topic_socket(
        asgi._Port(_noop_send), handshake, websocket_scope([])
    )
    assert isinstance(socket, TopicSocket)
    assert socket.handshake is handshake


async def _noop_send(message: object) -> None:
    del message


def test_port_sends_text_and_closes_once() -> None:
    sent: list[object] = []

    async def send(message: object) -> None:
        sent.append(message)

    async def scenario() -> None:
        port = asgi._Port(send)
        await port.send("hi")
        await port.close(4401)
        await port.close(4401)

    asyncio.run(scenario())
    assert sent == [
        {"type": "websocket.send", "bytes": None, "text": "hi"},
        {"type": "websocket.close", "code": 4401, "reason": None},
    ]


def test_port_close_ignores_a_peer_that_left() -> None:
    async def send(message: object) -> None:
        raise OSError

    asyncio.run(asgi._Port(send).close(1000))


def test_inbound_yields_text_and_bytes_until_disconnect() -> None:
    events = iter(
        [
            {"type": "websocket.receive", "text": "a", "bytes": None},
            {"type": "websocket.receive", "bytes": b"b"},
            {"type": "websocket.receive", "text": None, "bytes": None},
            {"type": "websocket.disconnect", "code": 1000},
        ]
    )

    async def receive() -> object:
        return next(events)

    async def scenario() -> list[str | bytes]:
        return [item async for item in asgi._Inbound(receive)]

    assert asyncio.run(scenario()) == ["a", b"b", b""]


def _communicator(
    app: object, headers: list[tuple[bytes, bytes]], path: str = "/_next/ws/"
) -> WebSocketCommunicator:
    return WebSocketCommunicator(app, path, headers=[_HOST, *headers])


@pytest.mark.django_db(transaction=True)
def test_app_serves_hello_to_a_same_origin_session(ticket: SocketTicket) -> None:
    async def scenario() -> None:
        communicator = _communicator(WebSocketApp(), [_ORIGIN, ticket.cookie])
        connected, _ = await communicator.connect()
        assert connected
        await communicator.send_json_to(ticket.subscribe_frame())
        hello = await communicator.receive_json_from()
        assert hello["type"] == "hello"
        assert list(hello["topics"]) == ["room:42"]
        await communicator.disconnect()

    asyncio.run(scenario())


def test_app_refuses_a_foreign_origin_before_accepting() -> None:
    async def scenario() -> None:
        communicator = _communicator(WebSocketApp(), [(b"origin", b"http://evil")])
        assert await communicator.connect() == (False, 1000)
        await communicator.wait()

    asyncio.run(scenario())


def test_app_without_a_session_accepts_then_closes_4401() -> None:
    async def scenario() -> None:
        communicator = _communicator(WebSocketApp(), [_ORIGIN])
        connected, _ = await communicator.connect()
        assert connected
        assert await communicator.receive_json_from() == {
            "type": "error",
            "code": "auth",
        }
        assert await communicator.receive_close() == Close.SESSION
        await communicator.wait()

    asyncio.run(scenario())


def test_app_joins_a_repeated_origin_and_refuses_it() -> None:
    async def scenario() -> None:
        communicator = _communicator(WebSocketApp(), [_ORIGIN, _ORIGIN])
        assert await communicator.connect() == (False, 1000)
        await communicator.wait()

    asyncio.run(scenario())


def test_app_logs_a_failed_authentication_and_closes_1011(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Failing(WebSocketApp):
        async def authenticate(self, scope: Scope) -> Handshake | None:
            raise RuntimeError

    async def scenario() -> None:
        communicator = _communicator(Failing(), [_ORIGIN])
        connected, _ = await communicator.connect()
        assert connected
        assert await communicator.receive_close() == Close.INTERNAL
        await communicator.wait()

    with caplog.at_level(logging.ERROR, logger="next.realtime"):
        asyncio.run(scenario())
    assert messages(caplog, "next.realtime.asgi") == [
        "Realtime WebSocket authentication failed"
    ]


def test_app_lets_a_cancelled_authentication_propagate() -> None:
    class Cancelled(WebSocketApp):
        async def authenticate(self, scope: Scope) -> Handshake | None:
            raise asyncio.CancelledError

    events = iter([{"type": "websocket.connect"}])

    async def receive() -> object:
        return next(events)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(Cancelled()(websocket_scope([_HOST, _ORIGIN]), receive, _noop_send))


def test_app_without_a_session_tolerates_a_peer_that_left() -> None:
    sent: list[str] = []
    events = iter([{"type": "websocket.connect"}])

    async def receive() -> object:
        return next(events)

    async def send(message: dict[str, object]) -> None:
        sent.append(str(message["type"]))
        if message["type"] == "websocket.send":
            raise OSError

    scope = websocket_scope([_HOST, _ORIGIN])
    asyncio.run(WebSocketApp()(scope, receive, send))
    assert sent == ["websocket.accept", "websocket.send", "websocket.close"]


def test_app_leaves_quietly_when_the_client_never_connects() -> None:
    async def receive() -> object:
        return {"type": "websocket.disconnect", "code": 1006}

    async def send(message: object) -> None:
        raise AssertionError(message)

    asyncio.run(WebSocketApp()(websocket_scope([_HOST, _ORIGIN]), receive, send))


def test_app_rejects_a_non_websocket_scope() -> None:
    with pytest.raises(ValueError, match="not http"):
        asyncio.run(WebSocketApp()({"type": "http"}, _noop_receive, _noop_send))


async def _noop_receive() -> object:
    return {"type": "websocket.disconnect", "code": 1000}


def test_application_serves_http_through_the_project_app() -> None:
    sent: list[object] = []

    async def send(message: object) -> None:
        sent.append(message)

    router = application(_http_ok)
    asyncio.run(router({"type": "http"}, _noop_receive, send))
    assert sent[0]["status"] == 204


@pytest.mark.parametrize(
    ("path", "root_path", "accepted"),
    [
        ("/_next/ws/", "", True),
        ("/app/_next/ws/", "/app", True),
        ("/app", "/app", False),
        ("/other/_next/ws/", "/app", False),
        ("/elsewhere/", "", False),
    ],
)
def test_application_routes_only_the_configured_path(
    path: str, root_path: str, *, accepted: bool
) -> None:
    calls: list[str] = []

    class Recording(WebSocketApp):
        async def __call__(
            self, scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
        ) -> None:
            calls.append(scope["path"])

    async def scenario() -> None:
        communicator = WebSocketCommunicator(
            application(ASGIHandler(), websocket=Recording()), path
        )
        communicator.scope["root_path"] = root_path
        if accepted:
            await communicator.wait()
        else:
            assert await communicator.connect() == (False, 1000)
            await communicator.wait()

    asyncio.run(scenario())
    assert calls == ([path] if accepted else [])


async def _django_middleware(
    scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    await ASGIHandler()(scope, receive, send)


async def _reading_then_failing(
    scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    await receive()
    msg = "no route"
    raise LookupError(msg)


@pytest.mark.parametrize(
    "http_app",
    [
        lambda: ASGIStaticFilesHandler(ASGIHandler()),
        lambda: _django_middleware,
        lambda: _reading_then_failing,
    ],
    ids=["static", "middleware", "read-first"],
)
def test_application_refuses_another_path_a_wrapped_django_rejects(
    http_app: Callable[[], object], caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        communicator = WebSocketCommunicator(application(http_app()), "/elsewhere/")
        assert await communicator.connect() == (False, 1000)
        await communicator.wait()

    with caplog.at_level(logging.DEBUG, "next.realtime.asgi"):
        asyncio.run(scenario())
    (record,) = [r for r in caplog.records if r.name == "next.realtime.asgi"]
    assert record.levelno == logging.DEBUG
    assert "rejected the WebSocket at /elsewhere/" in record.getMessage()


def test_application_reraises_an_app_that_failed_after_sending() -> None:
    async def router(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        await receive()
        await send({"type": "websocket.accept", "subprotocol": None, "headers": []})
        msg = "broke after accept"
        raise LookupError(msg)

    async def send(message: object) -> None:
        return None

    scope = websocket_scope([])
    scope["path"] = "/chat/"

    async def receive() -> object:
        return {"type": "websocket.connect"}

    with pytest.raises(LookupError, match="broke after accept"):
        asyncio.run(application(router)(scope, receive, send))


def test_application_lets_a_custom_router_accept_another_path() -> None:
    async def router(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        await receive()
        await send({"type": "websocket.accept", "subprotocol": None, "headers": []})

    async def scenario() -> None:
        communicator = WebSocketCommunicator(application(router), "/chat/")
        assert await communicator.connect() == (True, None)
        await communicator.wait()

    asyncio.run(scenario())


def test_application_passes_other_socket_paths_to_a_wrapping_app() -> None:
    seen: list[tuple[str, str]] = []

    async def router(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        seen.append((scope["type"], scope["path"]))
        await receive()
        await send({"type": "websocket.close", "code": 4000, "reason": None})

    async def scenario() -> None:
        communicator = WebSocketCommunicator(application(router), "/chat/")
        assert await communicator.connect() == (False, 4000)
        await communicator.wait()

    asyncio.run(scenario())
    assert seen == [("websocket", "/chat/")]


@pytest.mark.parametrize("route", ["/live", "/live/", "/"])
def test_application_routes_the_configured_websocket_path(route: str) -> None:
    calls: list[str] = []

    class Recording(WebSocketApp):
        async def __call__(
            self, scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
        ) -> None:
            calls.append(scope["path"])

    async def scenario() -> None:
        router = application(ASGIHandler(), websocket=Recording())
        await WebSocketCommunicator(router, route).wait()
        refused = WebSocketCommunicator(router, "/_next/ws/")
        assert await refused.connect() == (False, 1000)
        await refused.wait()

    with override_settings(NEXT_FRAMEWORK={"REALTIME": {"WS_PATH": route}}):
        asyncio.run(scenario())
    assert calls == [route]


@pytest.mark.django_db()
@override_settings(FORCE_SCRIPT_NAME="/app")
def test_ticket_under_a_script_prefix_names_the_path_the_router_serves() -> None:
    calls: list[str] = []

    class Recording(WebSocketApp):
        async def __call__(
            self, scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
        ) -> None:
            calls.append(scope["path"])

    set_script_prefix(get_script_name(RequestFactory().get("/").environ))
    try:
        url = issue_socket_ticket(
            ("room:42",), authorizer_ref=ROOM_AUTHORIZER_REF
        ).grant.websocket_path
    finally:
        clear_script_prefix()

    async def scenario() -> None:
        router = application(_http_ok, websocket=Recording())
        await WebSocketCommunicator(router, url).wait()

    asyncio.run(scenario())
    assert url == "/app/_next/ws/"
    assert calls == [url]


def test_application_refuse_ignores_a_client_that_left_first() -> None:
    async def send(message: object) -> None:
        raise AssertionError(message)

    scope = websocket_scope([])
    scope["path"] = "/elsewhere/"
    asyncio.run(application(ASGIHandler())(scope, _noop_receive, send))


@pytest.mark.parametrize(
    "http_app",
    [ASGIHandler, lambda: ASGIStaticFilesHandler(ASGIHandler())],
    ids=["handler", "static"],
)
def test_application_answers_lifespan_for_django_and_closes_the_broker(
    http_app: Callable[[], ASGIHandler], monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[str] = []

    async def aclose() -> None:
        closed.append("broker")

    monkeypatch.setattr(asgi.broker_manager, "aclose", aclose)
    events = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])
    sent: list[str] = []

    async def receive() -> object:
        return next(events)

    async def send(message: dict[str, object]) -> None:
        sent.append(f"{message['type']}:{len(closed)}")

    asyncio.run(application(http_app())({"type": "lifespan"}, receive, send))
    assert sent == ["lifespan.startup.complete:0", "lifespan.shutdown.complete:1"]


def test_application_passes_lifespan_through_and_closes_the_broker_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []

    async def aclose() -> None:
        order.append("broker")

    async def lifespan_app(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        await send({"type": "lifespan.startup.complete"})
        order.append("app")
        await send({"type": "lifespan.shutdown.complete"})

    async def send(message: dict[str, object]) -> None:
        order.append(str(message["type"]))

    monkeypatch.setattr(asgi.broker_manager, "aclose", aclose)
    asyncio.run(application(lifespan_app)({"type": "lifespan"}, _noop_receive, send))
    assert order == [
        "lifespan.startup.complete",
        "app",
        "broker",
        "lifespan.shutdown.complete",
    ]


def test_application_builds_a_default_websocket_app() -> None:
    router = application(_http_ok)
    assert isinstance(router.websocket, WebSocketApp)
    assert router.http_app is _http_ok
    assert transports.active_transports() == ("ws", "sse")


def _lifespan_run(
    http_app: object, monkeypatch: pytest.MonkeyPatch, *, fail_close: bool = False
) -> list[str]:
    log: list[str] = []

    async def aclose() -> None:
        log.append("broker")
        if fail_close:
            raise ConnectionError

    async def drain() -> None:
        log.append("drain")

    monkeypatch.setattr(asgi.broker_manager, "aclose", aclose)
    monkeypatch.setattr(asgi, "drain", drain)
    events = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])

    async def receive() -> object:
        return next(events)

    async def send(message: dict[str, object]) -> None:
        log.append(str(message["type"]))

    asyncio.run(application(http_app)({"type": "lifespan"}, receive, send))
    return log


_ANSWERED = [
    "lifespan.startup.complete",
    "drain",
    "broker",
    "lifespan.shutdown.complete",
]


def test_application_answers_lifespan_for_middleware_around_django(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    django_app = ASGIHandler()

    async def middleware(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        await django_app(scope, receive, send)

    assert _lifespan_run(middleware, monkeypatch) == _ANSWERED


class LifespanHandler(ASGIHandler):
    """A Django handler that speaks lifespan, as django-asgi-lifespan's does."""

    started = False

    async def __call__(
        self, scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        if scope["type"] != "lifespan":
            await super().__call__(scope, receive, send)
            return
        while (await receive())["type"] != "lifespan.shutdown":
            await send({"type": "lifespan.startup.complete"})
            self.started = True
        await send({"type": "lifespan.shutdown.complete"})


@pytest.mark.parametrize(
    "wrap", [lambda app: app, ASGIStaticFilesHandler], ids=["handler", "static"]
)
def test_application_passes_lifespan_to_a_handler_subclass_that_speaks_it(
    wrap: Callable[[ASGIHandler], ASGIHandler], monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = LifespanHandler()
    assert _lifespan_run(wrap(handler), monkeypatch) == _ANSWERED
    assert handler.started


def test_application_replays_the_startup_a_failing_app_consumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def consuming(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        await receive()
        raise ValueError

    assert _lifespan_run(consuming, monkeypatch) == _ANSWERED


def test_application_answers_lifespan_for_an_app_that_returns_silently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def silent(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        del scope, receive, send

    assert _lifespan_run(silent, monkeypatch) == _ANSWERED


def test_application_reraises_a_lifespan_app_that_failed_after_answering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing(
        scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
    ) -> None:
        await send({"type": "lifespan.startup.complete"})
        raise RuntimeError

    with pytest.raises(RuntimeError):
        _lifespan_run(failing, monkeypatch)


def test_application_reports_a_broker_that_fails_to_close(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="next.realtime"):
        log = _lifespan_run(ASGIHandler(), monkeypatch, fail_close=True)
    assert log == [
        "lifespan.startup.complete",
        "drain",
        "broker",
        "lifespan.shutdown.failed",
    ]
    assert messages(caplog, "next.realtime.asgi")[0] == (
        "Realtime broker failed to close on shutdown"
    )


def test_app_past_its_connection_cap_turns_a_handshake_away_before_auth() -> None:
    limits = {"REALTIME": {"CONNECTIONS": {"MAX": 1, "RECONNECT": 2}}}

    async def scenario() -> None:
        app = WebSocketApp()
        app._admitted = 1
        communicator = _communicator(app, [_ORIGIN])
        connected, _ = await communicator.connect()
        assert connected
        frame = await communicator.receive_json_from()
        assert (frame["type"], frame["code"]) == ("error", "busy")
        assert 1 <= frame["retry"] <= 2000
        assert await communicator.receive_close() == Close.TRY_AGAIN
        await communicator.wait()
        assert app.live == 1

    with override_settings(NEXT_FRAMEWORK=limits):
        asyncio.run(scenario())


def test_app_paces_handshakes_with_its_bucket() -> None:
    limits = {"REALTIME": {"CONNECTIONS": {"RATE": 0.001, "BURST": 1}}}

    async def scenario() -> list[int | None]:
        app = WebSocketApp()
        codes: list[int | None] = []
        for _ in range(2):
            communicator = _communicator(app, [_ORIGIN])
            await communicator.connect()
            await communicator.receive_json_from()
            codes.append(await communicator.receive_close())
            await communicator.wait()
        assert app.live == 0
        return codes

    with override_settings(NEXT_FRAMEWORK=limits):
        assert asyncio.run(scenario()) == [Close.SESSION, Close.TRY_AGAIN]


@pytest.mark.django_db(transaction=True)
def test_shutdown_sends_every_live_socket_away_and_refuses_new_ones(
    ticket: SocketTicket,
) -> None:
    async def scenario() -> None:
        app = WebSocketApp()
        await app.shutdown()
        app._closing = False
        communicator = _communicator(app, [_ORIGIN, ticket.cookie])
        await communicator.connect()
        await communicator.send_json_to(ticket.subscribe_frame())
        assert (await communicator.receive_json_from())["type"] == "hello"
        assert app.live == 1
        await app.shutdown()
        frame = await communicator.receive_json_from()
        assert (frame["type"], frame["code"]) == ("error", "going_away")
        assert await communicator.receive_close() == Close.GOING_AWAY
        await communicator.wait()
        late = _communicator(app, [_ORIGIN, ticket.cookie])
        await late.connect()
        assert (await late.receive_json_from())["code"] == "going_away"
        assert await late.receive_close() == Close.GOING_AWAY
        await late.wait()

    asyncio.run(scenario())


class _Deaf:
    """A socket that ignores the request to go away."""

    def going_away(self, retry: int) -> None:
        del retry


async def _serving(unwound: list[str], *, stubborn: bool) -> None:
    try:
        await asyncio.Event().wait()
    finally:
        await asyncio.sleep(0)
        unwound.append("left")
        if stubborn:
            await asyncio.Event().wait()


@pytest.mark.parametrize(("stubborn", "done"), [(False, True), (True, False)])
def test_shutdown_cancels_a_socket_past_its_grace_and_awaits_its_unwinding(
    monkeypatch: pytest.MonkeyPatch, *, stubborn: bool, done: bool
) -> None:
    monkeypatch.setattr(asgi, "heartbeat_seconds", lambda: QUIET)

    async def scenario() -> None:
        app = WebSocketApp()
        unwound: list[str] = []
        serving = asyncio.ensure_future(_serving(unwound, stubborn=stubborn))
        app._live[_Deaf()] = serving
        await app.shutdown()
        assert unwound == ["left"]
        assert serving.done() is done
        serving.cancel()
        await asyncio.wait((serving,))

    asyncio.run(scenario())


class _DeafSocket(TopicSocket):
    def going_away(self, retry: int) -> None:
        del retry


class _DeafApp(WebSocketApp):
    def topic_socket(
        self, port: object, handshake: Handshake, scope: object
    ) -> TopicSocket:
        return _DeafSocket(port, handshake, limits=self.limits)


def test_a_connection_whose_socket_shutdown_cancelled_ends_without_an_error(
    monkeypatch: pytest.MonkeyPatch, ticket: SocketTicket
) -> None:
    monkeypatch.setattr(asgi, "heartbeat_seconds", lambda: QUIET)

    async def scenario() -> None:
        app = _DeafApp()
        communicator = _communicator(app, [_ORIGIN, ticket.cookie])
        await communicator.connect()
        await communicator.send_json_to(ticket.subscribe_frame())
        assert (await communicator.receive_json_from())["type"] == "hello"
        await app.shutdown()
        assert await communicator.future is None
        assert app.live == 0

    asyncio.run(scenario())


def test_a_connection_cancelled_by_its_server_cancels_its_socket(
    ticket: SocketTicket,
) -> None:
    async def scenario() -> None:
        app = WebSocketApp()
        communicator = _communicator(app, [_ORIGIN, ticket.cookie])
        await communicator.connect()
        await communicator.send_json_to(ticket.subscribe_frame())
        assert (await communicator.receive_json_from())["type"] == "hello"
        [serving] = app._live.values()
        communicator.future.cancel()
        with pytest.raises(asyncio.CancelledError):
            await communicator.future
        assert serving.cancelled()
        assert app.live == 0

    asyncio.run(scenario())
