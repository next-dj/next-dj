.. _deployment-wsgi-asgi:

WSGI and ASGI
=============

A next.dj project runs under WSGI or ASGI, and the choice decides the configuration and the hosts that suit it.

.. contents::
   :local:
   :depth: 2

Which to choose
---------------

WSGI is the default and suits most projects.
Pick WSGI when every response is synchronous and short lived, because a long-lived SSE connection occupies a worker while it waits.
A WSGI worker handles one request at a time, so size the worker count from the request rate and the average response time.
A patch stream holds its connection open until the source ends or the client disconnects, which outlives any reasonable sync worker timeout, so serve streams from ASGI workers rather than raising the WSGI worker timeout.

An ASGI worker multiplexes many concurrent SSE or WebSocket connections through its event loop.
ASGI is the right choice when the project uses any of these features.

- Server Sent Events for real time updates, including the patch streams described in :doc:`/content/topics/partial-rendering/sse`.
- WebSocket delivery through the built-in ``WebSocketApp``.
- Streaming responses that hold the connection open.

Async page code does not ask for ASGI.
A ``render``, an ``@context`` callable, or a dependency written as ``async def`` runs under WSGI too, on a background event loop, see :ref:`topics-pages-sync-callables`.

For a patch stream the server kind is a contract rather than a preference, and it binds in both directions.
``PatchEventStream`` inspects the request and refuses a mismatched pair in its constructor, because Django buffers a mismatched iterator fully before the first byte and an infinite stream would hang instead of flushing.
An async source under a WSGI request raises :class:`~django.core.exceptions.ImproperlyConfigured`, and so does a sync source under an ASGI request.
A sync source therefore belongs on WSGI and an async one on ASGI, and only the async path interleaves heartbeats, since a blocked ``next()`` has nothing to interrupt it without a thread.
See :doc:`/content/topics/partial-rendering/sse` for the source contract.

WSGI configuration
------------------

A standard ``config/wsgi.py`` works without modification.
See Django's :doc:`WSGI deployment guide <django:howto/deployment/wsgi/index>`.

.. code-block:: python
   :caption: config/wsgi.py

   import os

   from django.core.wsgi import get_wsgi_application

   os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
   application = get_wsgi_application()

A project that split its settings into a package sets ``config.settings.dev`` as this default in ``config/wsgi.py`` and ``config/asgi.py`` alike and exports ``DJANGO_SETTINGS_MODULE=config.settings.prod`` for the deployed process, see :doc:`/content/howto/split-settings-per-environment`.

Run with a production WSGI server such as ``gunicorn`` or ``uwsgi``.

.. code-block:: bash
   :caption: shell

   uv run gunicorn config.wsgi:application --workers 4 --bind 0.0.0.0:8000

The worker count in the command is a placeholder.
Set it from a load run against the target hardware and the measured concurrency and request duration, see `Estimate capacity and scale out`_.

.. note::

   The default ``sync`` worker serves one request at a time, so a page with deferred boundaries is assembled whole before the first byte and never streams.
   For streamed boundaries run ``gthread`` with ``--threads`` above one, or serve the project from an ASGI server.
   ``DEFER["DELIVERY"]["OPTIONS"]["SYNC_WORKERS"]`` set to ``"stream"`` streams from a single-request worker anyway and holds the worker for the whole stream.
   See :doc:`/content/topics/boundaries/streaming` for what decides whether a response streams, and :doc:`boundaries` for the threads, connections, and limits of each server.

ASGI configuration
------------------

A standard ``config/asgi.py`` works without modification.
See Django's :doc:`ASGI deployment guide <django:howto/deployment/asgi/index>`.

To accept realtime WebSockets, wrap Django's HTTP ASGI application with ``next.realtime.application``.
The wrapper serves the socket at ``REALTIME['WS_PATH']`` and sends everything else to Django, so no extra package is needed.
Creating the ``WebSocketApp`` marks the process as serving WebSocket, and the default ``TRANSPORTS`` then offers ``ws`` before ``sse``.
The socket accepts an Origin that names its scheme and validated ``Host`` or matches ``CSRF_TRUSTED_ORIGINS``, as Django's CSRF check does, and it refuses a connection with no Origin.
Behind a TLS-terminating proxy, set ``SECURE_PROXY_SSL_HEADER`` so the ``https`` Origin matches, which CSRF already needs.
Pass ``WebSocketApp(origins=[...])`` to ``application(..., websocket=...)`` when the public origin differs from those.
See :doc:`/content/howto/stream-over-websockets`.

.. code-block:: python
   :caption: config/asgi.py

   import os

   from django.core.asgi import get_asgi_application

   from next.realtime import application as realtime_application

   os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
   application = realtime_application(get_asgi_application())

Run with an ASGI server such as ``uvicorn``.
Install ``uvicorn[standard]``, because the WebSocket transport needs a WebSocket library that the bare ``uvicorn`` package does not bring.
Without one uvicorn refuses the upgrade, and the client falls back to SSE.

.. code-block:: bash
   :caption: shell

   uv run uvicorn config.asgi:application --host 0.0.0.0 --port 8000 --workers 4 --ws-max-size 65536

The ``--workers`` value is a placeholder, see `Estimate capacity and scale out`_.
The socket closes an inbound frame larger than 64 KiB with ``1009`` anyway, and ``--ws-max-size 65536`` keeps uvicorn from buffering up to 16 MiB first.
Uvicorn pings every 20 seconds by default, which the socket does not need, so ``--ws-ping-interval`` is a deployment decision and a server-level ping is only an extra layer.

An open SSE stream of a ``TopicStream`` or a ``PatchEventStream`` does not end by itself, and uvicorn waits for every open response before it stops.
One such stream therefore keeps uvicorn from stopping unless ``--timeout-graceful-shutdown`` is set, so set it on every deployment that serves a stream.
Once that time passes uvicorn cancels the stream and runs the lifespan shutdown, which closes the broker.
uvicorn closes every WebSocket with ``1012`` before that, so no ``going_away`` frame goes out, and the clients spread their returns by the ``reconnect`` their ``hello`` named.

Behind gunicorn, use the uvicorn worker class from the ``uvicorn-worker`` package, ``gunicorn config.asgi:application -k uvicorn_worker.UvicornWorker``.
Every worker imports ``config/asgi.py`` itself, so each one mounts the socket and offers ``ws``.

The development server needs no separate command.
``manage.py runserver`` serves the ASGI application that ``ASGI_APPLICATION`` names once the configured ``DEV_SERVER``, uvicorn by default, is installed, and ``next`` has to sit above ``django.contrib.staticfiles`` in ``INSTALLED_APPS`` for its command to win.
See :doc:`/content/ref/management` for the rule.

Split deployments
~~~~~~~~~~~~~~~~~

A project may serve its pages from a WSGI deployment and run the socket in a separate ASGI deployment, or put a gateway of its own in front.
The process that renders the pages never mounts a ``WebSocketApp``, so the automatic selection keeps it on SSE.
List ``"ws"`` in ``REALTIME['TRANSPORTS']`` there, which the framework trusts as written.
The first ticket negotiation in such a process logs one warning on the ``next.realtime.transports`` logger that the process mounts no WebSocket, which a split deployment expects and a logging filter on that logger silences.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "REALTIME": {
           "TRANSPORTS": ["ws", "sse"],
       },
   }

Route ``WS_PATH`` to the ASGI deployment at the proxy, and share ``SECRET_KEY``, the session store, and the broker between both.
The explicit list also makes ``manage.py check`` run the WebSocket session checks, :checkcode:`next.realtime.W001` and :checkcode:`next.realtime.W002` among them, in the WSGI project.
Put ``"sse"`` alone in the list to turn WebSocket off whatever is mounted.

Reverse proxy
-------------

Place a reverse proxy in front of either server for TLS termination and connection handling.
The most common choice is ``nginx`` or ``caddy``.

A patch stream asks the proxy to stay out of the way, and ``PatchEventStream`` states that in the response itself.
It sets ``Cache-Control: no-cache, no-transform`` so no intermediary caches an event frame or recompresses the body, and ``X-Accel-Buffering: no`` so nginx forwards each frame rather than filling a buffer first.
What the headers cannot state is the connection lifetime, so raise the proxy read and send timeouts above the expected stream duration and turn response buffering off for the streaming route on any proxy that ignores the hint.

A manual ``PatchEventStream`` with an async source sends a comment heartbeat every ``SSE.HEARTBEAT_SECONDS`` to keep a quiet connection from being reaped, and one with a sync source sends none, so a sync source behind an idle timeout supplies its own keepalive.
A ``TopicStream`` sends its heartbeat every ``SSE.HEARTBEAT_SECONDS`` seconds under WSGI and ASGI alike, and the WebSocket sends a ``ping`` frame every ``REALTIME['HEARTBEAT']`` seconds.

An SSE stream gives the database connections of its request back as it opens, so an open stream does not keep a connection of the database for its request.
A source of a ``PatchEventStream`` that queries closes its own connection, see :doc:`/content/topics/partial-rendering/sse`.

For WebSockets, configure the proxy to forward ``Upgrade`` and ``Connection`` headers, set its read timeout above the connection lifetime, and allow heartbeats through without buffering.
Keep ``REALTIME['HEARTBEAT']`` and ``SSE.HEARTBEAT_SECONDS``, 25 seconds each by default, below the shortest proxy or load balancer idle timeout.
A WebSocket client closes a socket whose ``hello`` has not arrived within five seconds of opening, and the server sends ``hello`` only once the broker confirms the subscription, so a slow broker shows up as repeated connections and then as SSE fallback, see :ref:`ref-client-stream-returns`.
Over both transports the client counts a connection as lost after two and a half silent heartbeats, so a proxy that buffers the stream makes it connect again and again.
See :doc:`/content/topics/partial-rendering/sse` and :doc:`/content/howto/stream-over-websockets`.

.. _deployment-framework-paths:

Framework paths
~~~~~~~~~~~~~~~

The framework serves its own endpoints, most of them under ``/_next/`` outside the URL space of the pages.
The proxy forwards each of them to the application, and it forwards ``WS_PATH`` with the WebSocket upgrade headers.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Path
     - Serves
   * - ``/_next/form/<uid>/``
     - Every form action, whatever page renders the form.
   * - ``/_next/csrf/``
     - A CSRF token for a page whose HTML omits it.
   * - ``/_next/routes/<digest>/``
     - The route table of the client router.
   * - ``REALTIME['WS_PATH']``, ``/_next/ws/`` by default
     - The realtime WebSocket.
   * - ``/sitemap.xml`` and ``/sitemap-<section>.xml``
     - The sitemap built from ``sitemap.py``, open to every visitor.
   * - ``/robots.txt``
     - The robots file built from the module ``SEO["ROBOTS"]`` names, open to every visitor.
   * - The gateway introspection path the URLconf of the project names
     - Ticket introspection for a WebSocket gateway, ``POST`` with the ``REALTIME['GATEWAY_TOKEN']`` bearer only, off until a URLconf includes ``next.realtime.urls``, see :ref:`security-realtime-gateway`.

A proxy rule keyed on a page prefix, such as an IP allowlist on ``/staff/``, does not reach the actions of those pages, because they post to ``/_next/form/<uid>/``.
State the access in the ``page.py`` that owns the action or on the action itself, where the dispatcher enforces it, see :doc:`/content/security/actions`.

.. _deployment-slow-clients:

Slow clients and streamed pages
-------------------------------

A streamed page sends ``X-Accel-Buffering: no``, so a client that reads slowly reaches the application through the proxy.
Under ASGI each write waits on the server loop, and one the client has not taken after ``DEFER["WRITE_TIMEOUT"]`` seconds, ten by default, closes the stream, frees its slot of ``MAX_STREAMS`` and its jobs, and logs a warning to ``next.defer``.
The socket itself stays with the server and the proxy.
Under WSGI the server writes on the worker thread, which the application cannot interrupt, so a client that stops reading holds the thread, the stream slot, and the connections of the request for as long as the server waits on the socket.
A client that left is noticed at the next write, which comes at the latest once the jobs settle or ``DEADLINE`` plus ``WRITE_GRACE`` cuts the stream.
The proxy bounds both cases, and ``send_timeout`` of nginx, set a few seconds above ``DEADLINE``, closes a connection whose client takes nothing for that long.

.. code-block:: nginx
   :caption: nginx.conf

   location / {
       proxy_pass http://app;
       proxy_read_timeout 30s;
       send_timeout 15s;
   }

.. _deployment-compression:

Compression behind a proxy
--------------------------

The application compresses its own responses when ``next.middleware.CompressionMiddleware`` is listed, and it sets ``Content-Encoding`` and ``Vary: Accept-Encoding`` itself.
A proxy or a CDN that finds ``Content-Encoding`` on a response passes the body through, so the default needs no proxy setting.
One layer compresses.
Two layers repeat the work, and a layer that buffers a streamed page to compress it removes the early shell.

When the proxy compresses everything it forwards, turn the application's compression off.

.. code-block:: python
   :caption: config/settings/prod.py, the added keys

   NEXT_FRAMEWORK = {"COMPRESSION": {"ENABLED": False}}

``ENABLED`` set to ``False`` switches off the middleware and every self-compressing stream.
A proxy that compresses must forward each write of a streamed page as it arrives, and one that buffers is stated through ``DEFER["SERVER"]["OPTIONS"]["INCREMENTAL"]``, see :doc:`platforms`.
When the application compresses, the proxy keeps ``Accept-Encoding`` in the cache key through ``Vary``, forwards the header to the application, and does not strip ``Content-Encoding``.
A page that sets ``Cache-Control: no-transform`` is left plain by the application while ``COMPRESSION["RESPECT_NO_TRANSFORM"]`` holds, and a proxy honours the same header.

Check from outside the proxy, since only that request shows what the client receives.

.. code-block:: bash
   :caption: shell

   curl -s -o /dev/null -D - -H "Accept-Encoding: gzip" https://example.com/ | grep -iE "content-encoding|vary"

One ``Content-Encoding`` and a ``Vary`` that names ``Accept-Encoding`` mean one layer compressed.
See :doc:`/content/topics/compression` and :doc:`/content/howto/enable-response-compression`.

Health checks
-------------

Add a health check page that returns ``200`` quickly.
A pure ``render`` function avoids the layout chain and the asset collector.

.. code-block:: python
   :caption: notes/pages/healthz/page.py

   from django.http import HttpRequest, JsonResponse

   def render(request: HttpRequest) -> JsonResponse:
       return JsonResponse({"status": "ok"})

Configure the load balancer or container orchestrator to hit ``/healthz/`` for liveness.

Concurrency notes
-----------------

A form dispatch and each render that follows it keep a dependency cache on their own request object, see :doc:`/content/topics/forms/validation-rerender`.
This is safe under both WSGI and ASGI because each cache lives on a request, not on the worker process.

The route manager and the components registry are process scoped.
Hot reload through ``route_manager.reload`` updates the running worker.
A multi worker deployment must trigger the reload from every worker or restart the process group.

Realtime publication has the same process boundary.
The default ``MemoryBroker`` reaches subscribers in one process only, so a deployment with several workers or hosts needs a shared broker such as ``RedisBroker``, and ``manage.py check --deploy`` reports :checkcode:`next.realtime.W007` until it has one.
See :ref:`howto-realtime-several-workers` for the gunicorn and uvicorn commands, ``--preload``, and several hosts.
A reconnect catches up from the broker's bounded replay log, and any gap the log cannot cover is repaired by a guarded HTTP zone resync.

A WebSocket loads its session from the cookie at the handshake and on every recheck.
A recheck also runs at the session's deadline, so a session that ``SESSION_SAVE_EVERY_REQUEST`` renews keeps its socket open.
Under load a session cache that evicts live entries closes sockets with ``4401``, so size the session cache for the open connections or use the ``db`` or ``cached_db`` engine.

.. _deployment-capacity:

Estimate capacity and scale out
-------------------------------

The framework fixes no capacity figure, because the number a process holds depends on the hardware, the broker, the proxy, and the work the pages do.
Measure it on the install that serves the traffic.

Watch these signals during a run and in production.

- Delivery latency from publish to the client and the count of lost or replayed messages.
- Zone GETs per publication, since a ``refresh`` brings one from every page on screen that shows the zone, an open layer included, counted by ``zone_rendered`` beside ``message_published`` and shed reads by ``zone_shed``, while retries and the deferred components of the zone add requests, see :ref:`topics-realtime-cost`.
- Server CPU of every ASGI process, since the event loop is single threaded.
- The Redis subscription pool, which holds one connection per event loop for its shared feed and one per blocking WSGI stream, and a full pool refuses the next stream and makes the browser reconnect, while publishing runs on a separate command pool.
- The Redis ``maxclients`` limit, which all processes share.
- The session cache, which closes sockets with ``4401`` when it evicts live sessions.
- The handler thread pool, which runs sync upstream handlers and queues an event while every thread of it or of its connection's share is busy.
- File descriptor limits of the process and connection limits of the proxy and load balancer.
- Presence cost, which grows with the attendee count and the ``REALTIME['PRESENCE']['SIZE']`` member cap.
- Replay cost, which grows with ``REALTIME['REPLAY']['SIZE']`` and the size of each message.

Scale out with more ASGI processes behind one ``RedisBroker``, on one host or several.
The broker carries every publication to the subscribers of every process, so no process needs to know where a client sits, and sticky sessions are not required.
Set ``OPTIONS['SUBSCRIBE_MAX_CONNECTIONS']`` of the broker to the event loops and blocking streams a process serves at its peak, since the streams of one event loop share one feed connection.
The command pool, sized by ``OPTIONS['CLIENT']['max_connections']``, needs only as many connections as the process runs Redis calls at once.
Keep the sum of both pools across processes under the Redis ``maxclients``, see :doc:`/content/howto/fan-out-across-processes-with-redis`.
Repeat the load run after each change of process count, pool size, or replay and presence caps, and run it before launch against the shared broker, see :doc:`checklist`.

See also
--------

.. seealso::

   :doc:`checklist` for the deployment checklist.
   :doc:`settings` for the production settings.
