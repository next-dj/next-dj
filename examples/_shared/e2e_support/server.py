import asyncio
import socket
import threading
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from typing import override

import pytest
import uvicorn
from asgiref.typing import ASGIApplication
from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler
from django.core.asgi import get_asgi_application

from next import realtime
from next.testing import override_websocket_mount


WEBSOCKET_IMPLEMENTATION = "websockets-sansio"

DRAIN_POLL_S = 0.01

HANG_S = 30.0
"""The seconds after which a server that does not answer counts as hung."""


class LiveAsgiServer(uvicorn.Server):
    """Uvicorn server a browser suite drives from its own thread, cut and drained."""

    def __init__(self, config: uvicorn.Config) -> None:
        """Create the server with an unset readiness event and no loop yet."""
        super().__init__(config)
        self.ready = threading.Event()
        self.loop: asyncio.AbstractEventLoop | None = None

    @property
    def url(self) -> str:
        """The origin the server listens on."""
        return f"http://{self.config.host}:{self.config.port}"

    def drop_connections(self, timeout: float = HANG_S) -> None:
        """Abort every open connection the way a cut network would."""
        loop = self.loop
        if loop is None:
            pytest.fail("the ASGI server has not started yet.")
        aborted = asyncio.run_coroutine_threadsafe(self._abort_connections(), loop)
        try:
            aborted.result(timeout)
        except TimeoutError:
            aborted.cancel()
            pytest.fail(f"the ASGI server did not cut its connections in {timeout}s.")

    def drain(self, timeout: float = HANG_S) -> None:
        """Wait until the browser closed every connection and each request finished.

        A request the browser dropped still runs to its `request_finished` here.
        """
        loop = self.loop
        if loop is None:
            pytest.fail("the ASGI server has not started yet.")
        settled = asyncio.run_coroutine_threadsafe(self._settled(), loop)
        try:
            settled.result(timeout)
        except TimeoutError:
            settled.cancel()
            pytest.fail(
                f"the ASGI server kept a connection or a task running past {timeout}s."
            )

    async def _abort_connections(self) -> None:
        for connection in list(self.server_state.connections):
            if connection.transport is not None:
                connection.transport.abort()

    async def _settled(self) -> None:
        state = self.server_state
        while state.connections or state.tasks:
            if state.tasks:
                await asyncio.wait(set(state.tasks))
            else:
                await asyncio.sleep(DRAIN_POLL_S)

    @override
    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        self.loop = asyncio.get_running_loop()
        await super().startup(sockets)
        self.ready.set()


@contextmanager
def serve_asgi(
    app: ASGIApplication, websocket: str = WEBSOCKET_IMPLEMENTATION, port: int = 0
) -> Generator[LiveAsgiServer]:
    """Serve an ASGI app under uvicorn on a local port in a thread, `0` picking one."""
    sock = socket.socket()
    try:
        # A restarted server takes its port back while old connections linger on it.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=sock.getsockname()[1],
            ws=websocket,
            lifespan="off",
            log_level="warning",
            timeout_graceful_shutdown=1,
            log_config=None,
        )
        server = LiveAsgiServer(config)
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
    except BaseException:
        sock.close()
        raise
    if not server.ready.wait(timeout=HANG_S):
        died = not thread.is_alive()
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        if died:
            pytest.fail("uvicorn exited while starting the ASGI app.")
        pytest.fail("uvicorn did not start the ASGI app in time.")
    try:
        yield server
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=5)


def project_application() -> ASGIApplication:
    """Return the project's HTTP app with its static files, as `runserver` serves it."""
    return ASGIStaticFilesHandler(get_asgi_application())


@contextmanager
def serve_realtime(
    websocket: str = WEBSOCKET_IMPLEMENTATION, port: int = 0
) -> Generator[LiveAsgiServer]:
    """Serve the project behind its realtime endpoint, its WebSocket advertised."""
    with override_websocket_mount():
        app = realtime.application(project_application())
        with serve_asgi(app, websocket, port) as server:
            yield server


class DrainedServers:
    """The live servers one test reaches, drained once its browser contexts closed."""

    def __init__(self, stack: ExitStack, server: LiveAsgiServer) -> None:
        """Start from the session server, the one every page of the suite loads from."""
        self._stack = stack
        self._servers = [server]

    @contextmanager
    def realtime(
        self, websocket: str = WEBSOCKET_IMPLEMENTATION, port: int = 0
    ) -> Generator[LiveAsgiServer]:
        """Advertise the WebSocket for the block, serving the realtime app to the drain.

        The server outlives the block, so the browser closes before its sockets drain.
        """
        with override_websocket_mount():
            app = realtime.application(project_application())
            server = self._stack.enter_context(serve_asgi(app, websocket, port))
            self._servers.append(server)
            yield server

    def drain(self) -> None:
        """Wait out every request the servers still run, the browser being gone."""
        for server in self._servers:
            server.drain()
