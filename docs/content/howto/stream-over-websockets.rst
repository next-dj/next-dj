.. _howto-stream-over-websockets:

Stream updates over WebSockets
==============================

Problem
-------

An application already renders an authorized ``TopicStream`` over SSE and needs WebSocket delivery for deployments that run under ASGI.

Solution
--------

Wrap Django's ASGI application with ``next.realtime.application``.
The same guarded page endpoint then negotiates the transport.
An importable topic authorizer is checked before the subscription and throughout the connection.
The socket is part of the framework and runs on plain ASGI, so an ASGI server is the only extra requirement.

.. contents::
   :local:
   :depth: 1

Walkthrough
-----------

Mount the socket
~~~~~~~~~~~~~~~~

The socket rechecks its session while it stays open, so ``SESSION_ENGINE`` stores sessions on the server, see :ref:`topics-realtime-signed-cookie` for the signed-cookie engine.

Wrap Django's HTTP ASGI application with ``next.realtime.application``.
The helper serves the socket at ``REALTIME['WS_PATH']``, loads the Django session from the cookie, and validates the WebSocket Origin the way Django's CSRF check does.

.. code-block:: python
   :caption: config/asgi.py

   import os

   from django.core.asgi import get_asgi_application

   from next.realtime import application as realtime_application

   os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
   django_application = get_asgi_application()
   application = realtime_application(django_application)

Creating the socket marks the process as serving WebSocket, so the default ``TRANSPORTS`` offers ``ws`` first and keeps ``sse`` as the fallback.
Nothing else needs configuring.
Set ``NEXT_FRAMEWORK["REALTIME"]["TRANSPORTS"]`` to ``["sse"]`` to disable WebSocket negotiation.

The existing guarded ``TopicStream`` page remains the subscription endpoint.
The browser first performs its normal GET with ``X-Next-Transport: ws``.
The response is ``application/json`` and contains a short-lived, session-bound ticket scoped to that stream's topics, transform, and authorizer.
The client sends the ticket in its first WebSocket frame and never places it in the URL.
A ``4xx`` reply other than ``429``, or an event stream in place of the ticket, sends the client to SSE, and it asks again after a ``5xx`` or five seconds without a reply.
A cookie that names a missing or expired session would fail the handshake.
In that case negotiation issues the ticket against a fresh session and the response rewrites the session cookie.
The signed-cookie engine has no session to create there, so a forged or expired signed cookie gets the ``406`` that a first visit gets.
See :ref:`topics-realtime` for the details.

Once the socket opens, its ``hello`` must arrive within five seconds, or the client closes the socket and tries again after a growing pause.
The server sends ``hello`` only after the broker confirms the subscription.
``RedisBroker`` waits up to five seconds for that confirmation.
A socket that keeps failing moves the stream to SSE, see :ref:`ref-client-stream-returns`.
See :ref:`ref-realtime-protocol` for every frame and close code.

.. code-block:: python
   :caption: polls/pages/polls/[int:id]/stream/page.py

   from django.http import HttpRequest
   from django.shortcuts import get_object_or_404
   from polls.models import Poll
   from polls.realtime import can_subscribe_topic

   from next.realtime import TopicStream
   from next.urls import DUrl

   def render(request: HttpRequest, poll_id: DUrl["id", int]) -> TopicStream:
       poll = get_object_or_404(Poll, pk=poll_id)
       return TopicStream(request, f"poll:{poll.pk}", authorize=can_subscribe_topic)

The authorizer is a synchronous, importable ``(user, topic)`` function that returns ``True`` to grant the topic.
The ``polls.realtime.can_subscribe_topic`` above is an example of one that a project writes, and :doc:`/content/howto/stream-live-updates-with-sse` defines it together with the rest of the page.
A stream without one, or with a ``transform``, ``authorize``, or ``presence`` callable that has no stable import path, answers negotiation with ``406`` and stays on SSE.
The socket rechecks the authorizer on the ``REALTIME['WORKER_POOL']`` threads rather than the single sync thread, so keep the callback's database work small.
:ref:`topics-realtime` covers the rechecks, the close codes, and the fallback.

Keep sensitive page data out of published topic payloads.
Publish a ``refresh`` operation for private zones.
Each subscriber then loads current HTML through its own guarded HTTP request and cookies.

Run the server
~~~~~~~~~~~~~~

``manage.py runserver`` of next.dj serves the project over ASGI on uvicorn and mounts the socket, so development needs no separate server command.
It needs uvicorn with a WebSocket implementation, which the ``standard`` extra installs.

.. code-block:: bash
   :caption: shell

   uv add "uvicorn[standard]"
   uv run python manage.py runserver

Django runs the command of the application listed first in ``INSTALLED_APPS``, so ``next`` has to come before ``django.contrib.staticfiles``.
The command serves the application that ``ASGI_APPLICATION`` names, and falls back to ``next.realtime.application`` over Django's ASGI handler when the setting is absent.

.. code-block:: python
   :caption: config/settings.py, the INSTALLED_APPS order and ASGI_APPLICATION

   INSTALLED_APPS = [
       "django.contrib.auth",
       "django.contrib.contenttypes",
       "django.contrib.sessions",
       "next",
       "django.contrib.staticfiles",
   ]

   ASGI_APPLICATION = "config.asgi.application"

The command restarts on code changes through Django's own autoreloader and serves static files under ``DEBUG``.
With ``staticfiles`` listed first, or with the default ``DEV_SERVER`` and no uvicorn, it is the WSGI ``runserver`` and clients stay on SSE.
The command caps inbound frames at 64 KiB and turns off the protocol ping of uvicorn, because the socket checks the liveness of its peer itself.
See :doc:`/content/ref/management` for the options.

Production runs several uvicorn workers, and :ref:`deployment-wsgi-asgi` gives the commands, the ``--ws-max-size`` flag, and the gunicorn worker class.
Size ``--workers`` from measurement, see :ref:`deployment-capacity`.
Every worker imports ``config/asgi.py`` itself, so each one mounts the socket and offers ``ws``.
The default ``MemoryBroker`` reaches subscribers in one process only.
Use ``RedisBroker`` once there is more than one worker, see :doc:`fan-out-across-processes-with-redis`.

The socket pings an idle peer once a ``NEXT_FRAMEWORK["REALTIME"]["HEARTBEAT"]``, 25 seconds by default, and drops a peer that stays silent or stops reading, see :ref:`ref-realtime-protocol`.
Keep the heartbeat below the idle timeout of every proxy in front of it.

The browser uses its ticket again on a return until the ticket expires, and negotiates a new one after that.
Tests drive the socket and the SSE stream with the helpers of :doc:`/content/ref/testing`.
A project on the signed-cookie session engine or another identity source binds tickets through :doc:`bind-tickets-to-your-own-identity`.
See :doc:`/content/deployment/wsgi-asgi` for proxy settings.

.. _howto-stream-over-websockets-origin:

Change the Origin or authentication
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The default Origin rule accepts the scheme and validated ``Host`` of the socket and ``CSRF_TRUSTED_ORIGINS``, and it refuses a connection with no Origin.
An explicit list replaces that rule.
Pass it to the socket and hand the socket to ``application``.

.. code-block:: python
   :caption: config/asgi.py

   import os

   from django.core.asgi import get_asgi_application

   from next.realtime import WebSocketApp, application as realtime_application

   os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
   django_application = get_asgi_application()
   socket = WebSocketApp(origins=["https://example.com", "https://*.example.org"])
   application = realtime_application(django_application, websocket=socket)

The entries follow the ``CSRF_TRUSTED_ORIGINS`` format, and an empty or malformed list raises ``ValueError`` at startup.

A subclass overrides ``allow_origin`` for a rule of its own.
It overrides ``authenticate`` to take the identity from somewhere other than the session cookie, such as a header set by a trusted proxy.
That proxy strips any copy of the header the client sent, and the application is reachable only through it, or any client claims any identity.
``authenticate`` returns a ``next.realtime.socket.Handshake`` or ``None`` for a refusal, which closes the socket with ``4401``.
The ``credential`` of the handshake has to be the one the ticket was issued under, because the ticket is bound to it and every recheck hands it back to the ticket binding.

.. code-block:: python
   :caption: realtime/socket.py

   from asgiref.typing import WebSocketScope

   from next.realtime import WebSocketApp

   class PartnerSocket(WebSocketApp):
       def allow_origin(self, origin: str | None, scope: WebSocketScope) -> bool:
           return origin == "https://partner.example.com" or super().allow_origin(
               origin, scope
           )

.. warning::

   An ``allow_origin`` override never returns ``True`` for an ``origin`` of ``None`` or for an origin it does not trust by name, because a browser sends the session cookie with a cross-site handshake and such a rule lets any site open the socket as the visitor.

A subclass can also override ``topic_socket(port, handshake, scope)`` to return its own ``TopicSocket`` subclass.
The override passes ``tunnel=self.tunnel(scope)`` and ``limits=self.limits`` on, or the socket runs no tunneled requests.

.. _howto-stream-over-websockets-router:

Mount the socket inside another ASGI router
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The shortest route wraps the whole router in ``next.realtime.application``.
It serves ``WS_PATH`` itself, passes every other WebSocket path and the lifespan to the router, and closes the broker on shutdown.

.. code-block:: python
   :caption: config/asgi.py

   import os

   from django.core.asgi import get_asgi_application

   os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
   django_application = get_asgi_application()

   from channels.routing import ProtocolTypeRouter, URLRouter
   from chat.consumers import ChatConsumer
   from django.urls import path

   from next.realtime import application as realtime_application

   router = ProtocolTypeRouter(
       {
           "http": django_application,
           "websocket": URLRouter([path("chat/", ChatConsumer.as_asgi())]),
       }
   )
   application = realtime_application(router)

A Starlette application is wrapped the same way.

``WebSocketApp`` is also an ordinary ASGI application, so a project that already routes WebSockets can mount it as one route instead.
The route path has to match ``REALTIME['WS_PATH']``, because the ticket tells the browser that URL.

A project on Django Channels adds it to its own ``URLRouter``.
The socket loads the session itself, so leave ``AuthMiddlewareStack`` out of that route.
Pass the Django ASGI application as ``http_app``, because the socket runs tunneled requests through it.
A bare mounted socket and a ``TopicSocket`` gateway run no tunneled requests.

.. code-block:: python
   :caption: config/asgi.py

   import os

   from django.core.asgi import get_asgi_application

   os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
   django_application = get_asgi_application()

   from channels.routing import ProtocolTypeRouter, URLRouter
   from django.urls import path

   from next.realtime import WebSocketApp

   socket = WebSocketApp(http_app=django_application)
   application = ProtocolTypeRouter(
       {
           "http": django_application,
           "websocket": URLRouter([path("_next/ws/", socket)]),
       }
   )

A Starlette application mounts it as a WebSocket route with the same ``http_app`` argument.

.. code-block:: python
   :caption: app.py

   from django.core.asgi import get_asgi_application
   from starlette.applications import Starlette
   from starlette.routing import WebSocketRoute

   from next.realtime import WebSocketApp

   django_application = get_asgi_application()
   socket = WebSocketApp(http_app=django_application)
   app = Starlette(routes=[WebSocketRoute("/_next/ws/", socket)])

Only ``application`` answers lifespan events and closes the broker on shutdown.
A router that mounts the bare socket runs the same steps in its own shutdown hook.
It sends the live sockets away through ``WebSocketApp.shutdown()``, waits for the tunneled requests still running, and closes the broker.

.. code-block:: python
   :caption: config/shutdown.py

   from next.realtime import WebSocketApp
   from next.realtime.manager import broker_manager
   from next.realtime.tunnel import drain

   async def close_realtime(socket: WebSocketApp) -> None:
       await socket.shutdown()
       await drain()
       await broker_manager.aclose()

Serve the protocol from a Python gateway
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A gateway built on another WebSocket library reuses the connection logic through ``TopicSocket``.
It supplies a ``SocketPort``, whose coroutines ``send`` and ``close`` write one text frame and close with a code, and a ``Handshake`` for the identity it accepted.
The sketch below uses the ``websockets`` library.

.. code-block:: python
   :caption: gateway.py

   import asyncio
   import os

   import django
   from django.http import parse_cookie
   from websockets.asyncio.server import ServerConnection, serve
   from websockets.exceptions import ConnectionClosed

   os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
   django.setup()

   from next.realtime import TopicSocket
   from next.realtime.frames import Close, error
   from next.realtime.socket import Handshake

   class Port:
       def __init__(self, connection: ServerConnection) -> None:
           self.connection = connection

       async def send(self, text: str) -> None:
           try:
               await self.connection.send(text)
           except ConnectionClosed as exc:
               raise OSError from exc

       async def close(self, code: int) -> None:
           await self.connection.close(code)

   async def inbound(connection: ServerConnection):
       try:
           async for message in connection:
               yield message
       except ConnectionClosed:
           return

   async def handler(connection: ServerConnection) -> None:
       cookies = parse_cookie(connection.request.headers.get("Cookie", ""))
       handshake = await Handshake.from_cookies(cookies)
       if handshake is None:
           await connection.send(error("auth"))
           await connection.close(Close.SESSION)
           return
       await TopicSocket(Port(connection), handshake).serve(inbound(connection))

   async def main() -> None:
       async with serve(handler, "0.0.0.0", 8765, origins=["https://example.com"]):
           await asyncio.get_running_loop().create_future()

   asyncio.run(main())

The gateway checks the Origin itself, here through the ``origins`` argument of ``serve``.
It runs in a process of its own.
The ``next`` imports follow ``django.setup()`` because they need a configured Django.
List ``"ws"`` in ``REALTIME['TRANSPORTS']`` in the project that renders the pages, and share ``SECRET_KEY``, the session store, and the broker with the gateway.
A process that lists ``ws`` without mounting the socket logs one warning on the ``next.realtime.transports`` logger at its first negotiation, which is expected when a gateway serves ``WS_PATH``, and a logging filter on that logger silences it.
``send`` has to raise ``OSError`` once the peer is gone, and ``close`` has to tolerate a peer that already left.
``Handshake.from_cookies`` asks the configured ticket binding for the credential of the cookies and loads its user on the ``REALTIME['WORKER_POOL']`` threads without writing to the store.
It returns ``None`` for no cookies or once the credential is gone.
``TopicSocket`` verifies the ticket from the ``sub`` frame against the handshake's ``credential`` itself, so the gateway never handles tickets.
A gateway that takes the identity from elsewhere builds ``Handshake(credential, user, expires_at)`` directly.
The credential is the one the ticket was issued under, and ``expires_at`` is an instant of ``next.ports.current_clock()`` or ``None``, see :ref:`ref-ports-clock`.
The handshake derives its opaque ``subject`` from the credential, and that digest is all a handler sees.
At ``expires_at`` the socket rechecks the credential and stays open when HTTP requests have renewed it.

Bring your own WebSocket server
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A gateway in Go, Rust, or Node cannot import the ticket code.
It asks the project's ticket introspection endpoint instead, which keeps the signing key and the session store inside Django.

The endpoint is off by default.
Include its URLs and set a bearer token that only the gateway knows.

.. code-block:: python
   :caption: config/urls.py

   from django.urls import include, path

   urlpatterns = [
       path("_next/realtime/", include("next.realtime.urls")),
   ]

.. code-block:: python
   :caption: config/settings.py, the added keys

   import os

   NEXT_FRAMEWORK = {
       "REALTIME": {
           "TRANSPORTS": ["ws", "sse"],
           "GATEWAY_TOKEN": os.environ["REALTIME_GATEWAY_TOKEN"],
       },
   }

A routed endpoint with no token refuses every caller, and ``manage.py check`` reports it as :checkcode:`next.realtime.E042`.
Keep the endpoint on an internal network, because only the gateway calls it.

The gateway follows these steps for each connection.

#. It accepts the upgrade on ``WS_PATH`` and keeps the raw ``Cookie`` header, after its own Origin check.
#. It reads the first frame, a ``sub`` frame, and takes the ticket from it.
#. It sends a ``POST`` to the endpoint with the bearer token, the ticket, and the cookie.
#. On ``200`` it reads ``topics``, subscribes to those topics on the broker, and sends ``hello`` and then ``patches`` frames as the specification describes.
   The ``hello`` names in ``reconnect`` the longest pause in milliseconds, at most 300000, before a client the gateway drops returns.
#. It answers a ``ping`` of the client with ``pong``.
#. It answers a ``403`` reply with ``4401``.
#. When the endpoint or the broker cannot serve, it sends ``{"type": "error", "code": "busy", "retry": <ms>}`` with a random delay and closes with ``1013``, so an outage does not read as a refusal.
#. Once ``expires_in`` seconds pass, it closes the socket with ``1001``, and the client reconnects with a fresh ticket that the endpoint checks against the session again.

.. code-block:: bash
   :caption: shell

   curl -X POST https://app.internal/_next/realtime/ticket/ \
     -H "Authorization: Bearer $REALTIME_GATEWAY_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"ticket": "<token from the sub frame>", "cookie": "sessionid=<key>"}'

.. code-block:: json
   :caption: 200 response

   {"topics": ["poll:7"], "user": "42", "expires_in": 1209600}

The reply names the user as a string primary key, or ``null`` for an anonymous visitor.
It never contains the session key or session data.
It leaves ``expires_in`` out when the session store keeps no deadline the endpoint can read, as the ``cache`` engine does.
The gateway then picks its own interval for the ``1001`` close.
A ``presence`` field appears only when the ticket's stream reports attendance.
It is ``"count"`` for a stream that shares the number of connections and ``"members"`` for one that also identifies its members.
A wrong bearer, a bad ticket, a lost session or a refused topic answers ``403`` with ``{"error": "denied"}`` whatever the reason.
An authorized call whose body is not JSON or lacks a string ``ticket`` or ``cookie`` answers ``400`` with ``{"error": "invalid"}``.
The endpoint refuses a ticket whose stream uses a transform by default, because a gateway cannot run Python.
A stream that serves such a gateway publishes already-filtered topics.

The default caller check is the bearer token.
A subclass of ``next.realtime.views.TicketIntrospectionView`` overrides ``authorize(request)`` to check a client certificate header or a source address, and ``grant(claims, user, expires_in)`` to change the reply.
A gateway that applies the transform itself gets a reply from an override of ``grant_transformed(claims, user, expires_in)``, which returns ``None`` by default and so keeps the ``403``.
Mount the subclass on a path of its own with ``as_view()``.

Pick a broker for several processes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For a single process, the default ``MemoryBroker`` works.
A deployment with several workers or hosts selects ``RedisBroker``, which shares publications and sequence numbers.
See :doc:`fan-out-across-processes-with-redis` for the setup.

Delivery is best-effort, and clients recover gaps by requesting their guarded zones over HTTP.
Use a durable outbox if the application needs guaranteed delivery after a database commit, see :doc:`deliver-events-durably`.

The same socket carries events from the page to the server and form submissions, see :ref:`topics-realtime-upstream` and :ref:`topics-realtime-tunnel`.

Verification
------------

``runserver`` prints ``Starting ASGI development server with the realtime WebSocket`` once the socket is mounted and uvicorn finds a WebSocket library.
Open a page with a stream and filter the browser's network panel by ``WS``.

- The ``GET`` of the stream page answers a JSON ticket whose ``transport`` is ``ws``.
- A request to ``/_next/ws/`` follows with status ``101``.
- Its messages start with the client ``sub`` frame and the server ``hello`` frame, and each publication adds a ``patches`` frame.

A page whose stream URL stays open as a ``text/event-stream`` request instead stayed on SSE, and the stream page answers ``406`` when it has no importable ``authorize`` callback.
A handshake from a foreign Origin is refused before it opens.

.. code-block:: bash
   :caption: shell

   curl -si http://127.0.0.1:8000/_next/ws/ -H "Connection: Upgrade" -H "Upgrade: websocket" -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" -H "Origin: https://evil.example" | head -1

The status line reads ``403``.

See also
--------

.. seealso::

   :doc:`/content/topics/realtime` for topic delivery and recovery guarantees.
   :doc:`/content/ref/realtime` for the complete API and the frame specification.
   :doc:`/content/deployment/wsgi-asgi` for ASGI deployment.
