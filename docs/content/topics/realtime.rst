.. _topics-realtime:

Realtime topics
===============

Realtime topics fan out small :term:`patch` instructions to connected pages.
The browser loads current HTML through the page's normal guarded HTTP request.

.. contents::
   :local:
   :depth: 1

What realtime is for
--------------------

A page that stays open goes stale when another user or a worker changes the data behind it.
Each open page reloads the changed zone through its own guarded request, so a subscriber never receives HTML rendered for someone else.
Over a WebSocket a page also sends small events and form submissions back to the server.

.. _topics-realtime-first-page:

A first live page
-----------------

A room page shows a score in a zone, a stream page beside it subscribes to the room's topic, and a button on the page scores a point and publishes a refresh of that zone.
The root layout renders ``{% collect_scripts %}``, which loads the client runtime, see :doc:`/content/topics/assets/js-context`.
``rooms`` is an installed app with a migration for its model.

.. code-block:: python
   :caption: rooms/models.py

   from django.db import models

   class Room(models.Model):
       code = models.SlugField(unique=True)
       score = models.PositiveIntegerField(default=0)

.. code-block:: python
   :caption: rooms/live.py

   from django.http import HttpRequest
   from rooms.models import Room

   from next.partial import Patches
   from next.realtime import publish

   def announce(room: Room, request: HttpRequest | None = None) -> None:
       publish(f"room:{room.code}", Patches(request).refresh(zone="scoreboard"))

.. code-block:: python
   :caption: rooms/pages/rooms/[slug:code]/page.py

   from django.db.models import F
   from django.http import HttpRequest, HttpResponseRedirect
   from django.shortcuts import get_object_or_404
   from rooms.live import announce
   from rooms.models import Room

   from next import action, context
   from next.forms import redirect_back
   from next.urls import DUrl

   @context("room")
   def room(code: DUrl[str]) -> Room:
       return get_object_or_404(Room, code=code)

   @action("score_point")
   def score_point(code: DUrl[str], request: HttpRequest) -> HttpResponseRedirect:
       scored = get_object_or_404(Room, code=code)
       Room.objects.filter(pk=scored.pk).update(score=F("score") + 1)
       announce(scored, request)
       return redirect_back(request)

.. code-block:: jinja
   :caption: rooms/pages/rooms/[slug:code]/template.djx

   {% zone "scoreboard" %}<p>{{ room.score }}</p>{% endzone %}
   {% form "score_point" %}<button type="submit">Score</button>{% endform %}
   <div data-next-stream="/rooms/{{ room.code }}/stream/"></div>

.. code-block:: python
   :caption: rooms/pages/rooms/[slug:code]/stream/page.py

   from django.http import HttpRequest

   from next.realtime import TopicStream
   from next.urls import DUrl

   def render(request: HttpRequest, code: DUrl[str]) -> TopicStream:
       return TopicStream(request, f"room:{code}")

``DUrl[str]`` reads the ``code`` segment of the URL, see :doc:`/content/topics/dependency-injection`.
Create a room in the shell, open ``/rooms/<code>/`` in two tabs, and press the button in one of them.
The other tab fetches its ``scoreboard`` zone again through its own request, and the tab that pressed skips the echo of its own update because the action passes its request.

A ``post_save`` receiver or a background task calls ``announce(room)`` without a request, because a ``refresh`` needs none.
A process outside the server, such as a task worker or ``manage.py shell``, reaches the open pages only through a shared broker, see :ref:`howto-realtime-several-workers`.
This runs on the development server over SSE with no further setting, and :doc:`/content/howto/stream-live-updates-with-sse` adds a form with fields and an ``authorize`` callback.

How one update travels
----------------------

1. The page renders a ``{% zone %}`` and a ``data-next-stream`` element that points at a stream page.
2. The client runtime requests the stream page, whose guard runs and whose ``render`` returns a ``TopicStream``.
   A process that mounts ``WebSocketApp`` answers with a signed :term:`ticket` and the client opens a WebSocket.
   Otherwise, or when the socket fails, the same URL serves Server-Sent Events.
3. The stream subscribes to the broker and sends ``next-hello`` with the current position of each topic.
4. A mutation calls ``publish(topic, Patches(request).refresh(zone=...))``, and the broker receives the message once the transaction commits.
5. The broker numbers the message and hands it to every stream subscribed to the topic, in one process with ``MemoryBroker`` or across processes with ``RedisBroker``.
6. The client checks the message against its cursor, drops the echo of its own request, and applies the patches.
   A ``refresh`` makes it fetch the zone through the page view with its own cookies and morph the fresh HTML in place.

The reverse path exists over a WebSocket only.
``Next.partial.stream.send`` sends an upstream event that a handler registered with ``@on`` receives, as `Upstream events`_ describes.
A form whose action opts in with ``transport="any"`` submits through the same socket and runs the ordinary HTTP pipeline, as `Form actions over WebSocket`_ describes.

.. mermaid::

   sequenceDiagram
       participant Tab as Browser tab
       participant Page as Page view
       participant Stream as TopicStream
       participant Broker
       Tab->>Stream: GET stream page, WebSocket or SSE
       Stream->>Broker: subscribe to topic
       Stream-->>Tab: next-hello
       Page->>Broker: publish refresh after commit
       Broker-->>Stream: numbered message
       Stream-->>Tab: next-patches
       Tab->>Page: zone GET with own cookies
       Page-->>Tab: zone HTML
       Tab->>Stream: upstream event or tunneled form, WebSocket only

SSE and WebSocket
-----------------

.. list-table::
   :header-rows: 1
   :widths: 22 39 39

   * - Aspect
     - SSE
     - WebSocket
   * - Server
     - WSGI or ASGI, the development server included.
     - ASGI with ``WebSocketApp`` mounted, for example through ``next.realtime.application``.
   * - Direction
     - Server to page.
     - Both ways, with upstream events and tunneled form actions.
   * - Requirements
     - None beyond the stream page.
     - An importable ``authorize`` callback, and with the default :term:`binding <ticket binding>` a session engine that stores sessions on the server, as `The signed-cookie session engine`_ explains.
   * - Role
     - The fallback every stream keeps.
     - Preferred when the process mounts it, with SSE taking over when negotiation is refused or the socket keeps failing, see :ref:`ref-client-stream-returns`.

The transports carry the same frames, apply the same access rules, and share one broker, so a page does not choose between them in code.

.. _topics-realtime-channels:

Compared with Django Channels
-----------------------------

next.dj neither uses nor requires Django Channels.
Its WebSocket runs on plain ASGI and loads the Django session itself, and topics travel through the next.dj broker rather than a channel layer.

.. list-table::
   :header-rows: 1
   :widths: 24 38 38

   * - Concern
     - Django Channels
     - next.dj realtime
   * - Server code for one live page
     - A consumer class, a route in the ASGI router, and a group join and leave per connection.
     - A stream page whose ``render`` returns ``TopicStream``.
   * - Access check
     - Written in the consumer, usually in ``connect``.
     - The access rule and guards of the stream page, then the ``authorize`` callback while the stream stays open.
   * - What a subscriber receives
     - Whatever the consumer sends, rendered for each connection or once for the group.
     - Patch instructions, and for a ``refresh`` the HTML its own guarded request renders.
   * - Fan-out across processes
     - A channel layer, such as ``channels_redis``.
     - ``RedisBroker``.
   * - Without a WebSocket
     - An HTTP consumer the project writes.
     - SSE on the same stream URL, under WSGI or ASGI.

Channels fits better where a project needs its own protocol over the socket, such as binary frames, state that lives in a consumer for the length of a connection, or a message a worker addresses to one connection.
The next.dj socket speaks only its own frames, for topics, upstream events, and tunneled form actions.
A project that already routes WebSockets with Channels mounts ``WebSocketApp`` as one route of its own router, as :ref:`howto-stream-over-websockets-router` shows.
It can instead wrap its whole router in ``next.realtime.application``, which serves ``WS_PATH`` itself and passes every other WebSocket path and the lifespan to the router.
Its consumers and channel layer keep running unchanged beside the next.dj socket, and a consumer reaches next.dj pages by awaiting ``apublish`` on a topic.

Where to start
--------------

1. :doc:`/content/howto/stream-live-updates-with-sse` builds a complete live page with a model, a vote form, a zone, and a stream page.
   :repo:`live-polls <tree/main/examples/live-polls>` is the same idea as a full project, see :doc:`/content/misc/examples`.
2. `Access while a stream is open`_ covers the ``authorize`` callback, tickets, and revocation.
3. :doc:`/content/howto/stream-over-websockets` mounts the socket and runs the server.
4. :doc:`/content/howto/fan-out-across-processes-with-redis` shares topics between workers and hosts.
5. `Presence`_ and `Upstream events`_ add who-is-watching counts and page-to-server events.

Publish after a mutation
------------------------

``publish`` accepts a ``Patches`` builder or a partial ``Envelope``.
The default ``on_commit=True`` delays sync publication until the selected database connection commits.
Pass ``using="analytics"`` when the mutation belongs to a non-default database, otherwise the default connection is used.
The callback is process-local and is not a durable outbox.
An ``apublish`` call publishes immediately through the backend's asynchronous API.
Both return the numbered ``Message`` once they have published, and a deferred ``publish`` returns ``None``.
A payload the topics reject raises ``TopicPayloadError``.
A malformed topic name or a topic in the reserved ``next:`` namespace raises ``InvalidTopicError``.

The request ID from a request-bound ``Patches`` builder is attached automatically.
This lets the browser ignore the update produced by its own successful action.
An explicit ``echo_of`` value on the builder takes precedence.

Topics accept only ``refresh``, ``event``, ``toast``, and ``remove`` operations.
The framework rejects HTML operations, custom operations, assets, form metadata, and CSRF state.
Use ``refresh(zone=...)`` when a subscriber must load private or request-specific HTML.
The browser then fetches that zone through its own guarded page request and session cookies.

A builder accepts the values every ``Patches`` method takes, dates, ``Decimal``, and lazy strings among them, see :ref:`ref-partial-values`.
An ``Envelope`` built by hand holds plain data alone, and any other value in it raises ``TopicPayloadError`` with the cause.
A lazy string takes the language active in the code that builds the patch, and every subscriber receives that text.
Publish ``refresh(zone=...)`` for a text each subscriber reads in a language of their own.

A deferred publication runs as a robust ``on_commit`` callback.
When the broker fails after the commit, Django logs the exception under the callback's qualified name, which names the topic, and the committed write still answers normally.
``publish(..., on_commit=False)`` and ``apublish`` call the broker at once, return the ``Message``, and raise the broker error to the caller.

Subscribe from an authorized page
---------------------------------

Return ``TopicStream`` from a page's ``render`` function, as the stream page of `A first live page`_ does.
The page's regular access checks and dependency resolution run before the stream opens.

The backend subscription is selected from the request's WSGI or ASGI type.
The broker wait timeout is the heartbeat interval of the transport, ``SSE.HEARTBEAT_SECONDS`` for SSE and ``REALTIME['HEARTBEAT']`` for a WebSocket, 25 seconds each by default.
The rest of this page calls either one the heartbeat.
Each SSE timeout writes a heartbeat comment under WSGI and ASGI alike, and a WebSocket times its pings, access rechecks, and presence refreshes by its interval.
Under WSGI, disconnect cleanup is best-effort at the next yield, write, or close.
Under ASGI, a client that stops reading is dropped one to two heartbeats after a write to it blocks.
Closing the stream releases the broker subscription.

An optional ``transform(message)`` runs for each subscriber and can return a safe ``Patches`` builder or ``Envelope``.
``transform``, ``authorize``, and ``presence`` each take a callable or its dotted path, such as ``"rooms.access.can_watch"``.
A dotted path is imported when the stream is built and reaches a WebSocket ticket as written.
Returning ``None`` suppresses the message for that subscriber.
A transform that raises or returns an unsafe payload suppresses the message the same way and logs the topic and the ``seq`` on ``next.realtime.delivery``, on a live message and on a replayed one alike.
``transform`` may be a plain function, an ``async def`` function, or an object whose ``__call__`` is either.
An async stream or a WebSocket awaits an async transform on the event loop and runs a sync one on the ``REALTIME['WORKER_POOL']`` threads.
A sync stream under WSGI runs an async transform to completion through ``async_to_sync``.

.. _topics-realtime-access:

Access while a stream is open
-----------------------------

Access to an open stream rests on these rules, on every transport.

- The page guard runs once, when the stream opens.
- An optional ``authorize(user, topic)`` callback on ``TopicStream`` rechecks each topic at most once per heartbeat interval.
- A revoked session or a denied topic ends the stream within about two heartbeat intervals, plus the time the transform and the callback take.

``authorize`` is a synchronous callable that returns ``True`` to grant the topic.
Any other value denies it, a truthy one or an ``async def`` coroutine included.
Each live connection also rechecks the session behind it.
The session counts as revoked when it was deleted, flushed, rotated, logged out, or now loads a different or inactive user.
A recheck runs when a broker message or a heartbeat arrives after the interval has elapsed.

``authorize`` also refuses by raising ``PermissionDenied``, ``PermissionError``, ``Http404``, or ``ObjectDoesNotExist``, as a view does.
A recheck that a database, a network, or a session store leaves without an answer is neither a grant nor a refusal.
The last grant then stands for one more interval, so a short outage ends no stream and a revocation may take that much longer.
A first check without an answer, a second one in a row, or one past the deadline of the session ends the stream and asks the client to return after a random delay.
:doc:`/content/ref/realtime` lists which errors count as no answer.

An SSE stream gives the database connections of its request back as it opens, so an open stream holds none of them.
Under WSGI it gives back the connections of the request thread after each recheck too.
A temporary table or a session setting that the view made before the stream opened is gone with the connection.
A connection inside an ``atomic`` block stays.
An async transform queries on the connection of the request, which the stream gives back after each message.
A sync one under ASGI queries on a thread of ``WORKER_POOL``, whose connections follow ``CONN_MAX_AGE``.

Revocation needs a session that was live when the stream opened.
An anonymous request whose cookie names a session that no longer exists drops that binding at open and streams anonymously, so only the page guard and ``authorize`` decide.
An authenticated request without a live session at open counts as revoked straight away.

How a denied stream ends
~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Cause
     - SSE
     - WebSocket
   * - ``authorize`` denies a topic
     - A terminal ``next-end`` frame whose data is ``{"code":"auth"}``.
       The client closes that stream, see :ref:`ref-client-stream-refused`.
     - The ``{"type":"error","code":"auth"}`` frame and close code ``4403``.
       The client falls back to SSE, where the same rules apply.
   * - The session is revoked
     - The stream ends without a frame.
       The client asks again with the current cookie and the page guard decides, a ``403`` closing the stream.
     - The ``{"type":"error","code":"auth"}`` frame and close code ``4401``.
       The client negotiates a new ticket at once and falls back to SSE when the socket refuses that one too.

.. _topics-realtime-tickets:

WebSocket tickets
~~~~~~~~~~~~~~~~~

When the process mounts a ``WebSocketApp``, the client can negotiate a WebSocket through this same guarded stream URL.
The signed ticket binds the current session to the topics, transform, and importable ``authorize`` callback chosen by the page.
A stream without a stable, importable ``authorize`` callback answers negotiation with ``406`` and stays on SSE.
The client sends the ticket in its first WebSocket frame and never in the URL.

- The first handshake does not consume the ticket, so it stays valid for every handshake until ``REALTIME['TICKET_MAX_AGE']`` elapses.
- A ticket grants at most 64 topics and lives ``TICKET_MAX_AGE`` seconds, 60 by default and at most 600, and a stream over more topics stays on SSE.
- A ticket is signed from ``SECRET_KEY`` and also verifies under ``SECRET_KEY_FALLBACKS``, so a rotation that keeps the old key as a fallback leaves outstanding tickets valid and dropping it invalidates them.
- The socket checks the request Origin before it accepts, and it rechecks the session and topic access before joining the broker and during the connection.

WebSocket works best with a session engine that stores sessions on the server, and :checkcode:`next.realtime.W002`, logged by ``WebSocketApp`` at startup, flags the signed-cookie engine under the default ticket binding, see `The signed-cookie session engine`_.
The socket loads its session from the cookie at the handshake and on every recheck, so a session cache that evicts live entries closes sockets with ``4401``.
Size the session cache for the open connections, or use the ``db`` or ``cached_db`` engine.

A negotiation writes to the session store.
Under the default ``SessionBinding`` a visitor without a live session gets a new session and its cookie, so every anonymous visitor who negotiates a WebSocket adds an entry to the store.
``SignedCookieBinding`` stores nothing on the server and sets a signed ``next_visitor`` cookie for an anonymous visitor instead, see `The signed-cookie session engine`_.

.. _topics-realtime-signed-cookie:

The signed-cookie session engine
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The signed-cookie session engine works with the default ticket binding only in part, and :checkcode:`next.realtime.W002` reports it.

- A first visit without a session cookie cannot negotiate a ticket, since the engine has no session key before it saves one, and neither can a forged or expired signed cookie.
  The negotiation answers ``406`` with ``session_unavailable`` and the client falls back to SSE.
- Any HTTP response that saves the session re-signs the cookie, so a ticket issued before that save no longer matches the handshake cookie.
  The socket closes with ``4401`` and the client continues over SSE.
- A signed cookie stays valid after logout until ``SESSION_COOKIE_AGE`` passes, so logging out leaves an open socket running, and only a password change or an inactive user revokes its session.

Setting ``NEXT_FRAMEWORK['REALTIME']['TICKET_BINDING']`` to ``"next.realtime.SignedCookieBinding"`` removes the first and the second limit.
It binds a signed-in user by primary key and auth hash and an anonymous visitor by a signed cookie.
Neither changes when the engine re-signs the session.
The third limit stays, because the signed cookie holds nothing on the server to delete.
The binding needs no server-side session engine.
Next to one it never rechecks the stored session, so :checkcode:`next.realtime.W006` suggests ``SessionBinding`` there.
A project with another source of identity writes a binding of its own, see :doc:`/content/howto/bind-tickets-to-your-own-identity`.

The ``db``, ``cache``, ``cached_db``, and ``file`` engines avoid all of these limits with the default binding.
A subclass that stores a hash of the session key hashes it in ``create_model_instance``, see :doc:`/content/ref/realtime`.

Sequences and epochs
--------------------

The broker numbers each topic with a ``seq`` that grows by one per publication.
Every counter also carries an ``epoch``, a random token the broker draws whenever the counter starts again, so a ``seq`` is unique only within its epoch.
A counter starts again after a broker restart, an evicted key, or a flushed cache, and the new epoch tells the client that its old cursor means nothing.
A topic that was never published reports the empty epoch and ``seq`` zero.

Every stream opens with ``next-hello``, sent once the broker subscription is live.
It lists the current position of each subscribed topic.

.. code-block:: json
   :caption: next-hello data

   {"protocol": 2, "server_time": 1761300000000, "topics": {"room:42": {"epoch": "9f2c41d07a3be851", "seq": 17}}, "transports": ["sse"]}

A ``next-patches`` frame of a topic carries ``topic``, ``epoch``, ``seq``, and ``server_time`` beside the ordinary patch envelope.
A subscriber transform that returns ``None`` produces a ``next-skip`` acknowledgment with ``topic``, ``epoch``, and ``seq``, so filtered messages still advance that subscriber's cursor.
A stream whose topic grant was denied ends with ``next-end``, described in `Access while a stream is open`_.

.. code-block:: json
   :caption: next-skip data

   {"topic": "room:42", "epoch": "9f2c41d07a3be851", "seq": 18}

.. _topics-realtime-change-topics:

Changing the topics of an open page
-----------------------------------

The URL in ``data-next-stream`` names the topics, so a page changes them by changing the URL, as a filter that picks another room does.
A patch that morphs the container is enough, and a script that sets the attribute itself calls ``Next.partial.mount([container])`` after it.
The runtime closes the old stream once no container names it and opens the new one.

A container that stays on the same page path carries the position it reached to its next URL, over SSE and WebSocket alike.
The new stream replays what the log holds after that position on each topic both streams carry, so an ``append`` does not repeat rows.
A topic the old stream did not carry is read as on a first ``hello``, and a nonzero sequence requests the zones of the page.
A container on another page takes no position along and starts from its own ``hello``.

Delivery guarantees
-------------------

Delivery is at most once and best-effort.
Bounded subscriber queues drop their oldest message when full, and a reconnect recovers only what the replay log still holds, see `Replay after a reconnect`_.
The in-memory broker is process-local, and ``manage.py check --deploy`` reports ``MemoryBroker`` as :checkcode:`next.realtime.W007`.
Use ``RedisBroker`` for multiple workers or hosts, so they share publication and sequence state.
An event that must not be lost goes through an outbox table, see :doc:`/content/howto/deliver-events-durably`.

The client keeps an ``(epoch, seq)`` cursor per topic.
On the first ``hello`` with a nonzero sequence, the client revalidates the page's zones because the HTML render may predate the subscription.
A frame whose ``seq`` skips ahead in the same epoch is a gap, and a frame or hello whose epoch differs from the cursor resets the cursor to the new position.
A change from the empty epoch of a topic that was never published at ``hello`` is contiguous when the frame's ``seq`` is ``1`` and a gap when it is higher.
Either case requests every zone the document holds at that moment, an open layer included, in one guarded GET per page with a comma-separated ``X-Next-Zone`` header.
A zone another GET is about to fill is asked for once that GET ends, see :ref:`topics-partial-rendering-zones-refresh`.
The gap check runs before the client drops its own echo, so an echoed frame cannot hide a lost one.

Each page view applies its own guards and cookies.
A stream event is a hint that state may have changed, and the zone GET renders the current state.
When the broker loses its connection, the stream ends without ``next-end``.
The server spreads the returns of the subscribers over ``REALTIME['CONNECTIONS']['RECONNECT']``, with that bound in a last ``retry:`` line over SSE and with a random delay under it in a ``busy`` frame ahead of ``1013`` over a WebSocket.
The browser reconnects, receives a fresh ``hello``, and resynchronises from it.

If a broker loses a topic's whole record, epoch and counter together as an evicted Redis hash does, between the page render and the subscription, a publication made in that window can be missed until the next change.

``on_commit`` prevents subscribers from refreshing before a database commit.
It does not make broker delivery durable if the broker is unavailable after commit.
Client disconnect also does not roll back a completed mutation or stop a synchronous ORM operation that is already running.

.. _topics-realtime-cost:

What a publication costs
------------------------

A ``refresh`` costs one zone GET per page on screen that shows the zone, so the zone traffic of a topic grows with the pages its subscribers have on screen and with its publication rate.
A layer counts as a page of its own, so a tab that shows the zone in a layer and beneath it sends one GET for each.
Several zones of one page refreshed by one publication share a GET.

The cases below cost more requests.

- A GET that gets no answer goes out again.
- A form reply that writes into the zone ends a GET on its way, and another one follows unless the reply renders the whole zone and its form was sent after the message came.
- Each ``load`` component of the zone, each ``visible`` one in view, and each ``manual`` one the visitor has opened is fetched on a request of its own after the zone, see :ref:`topics-boundaries-loading-zone-reload`.

A tab whose page has no such zone sends nothing.
It keeps the name, and sends the GET when a layer, a streamed boundary, or a navigation brings a render of the zone older than the message.
Each GET runs the access rule, the guards, and the context of the page as a visit does, which is the price of never sending one visitor's HTML to another.

The client sends the GET as the frame arrives, with no random delay.
Such a delay would make every tab show the change late to soften a burst that only a large topic causes.
The server sheds that burst instead, as the end of this section describes.

A message that arrives while the GET of the zone is in flight waits for its answer.
The messages that wait share the GET that follows, so the last one is never lost.
A GET that fails goes out again after a growing pause, and :ref:`topics-partial-rendering-zones-refresh` states every rule of a refresh.
A hidden tab holds no stream and fetches nothing until it shows again, see `Known limitations`_.

.. _topics-realtime-window:

A window for messages that come in a burst
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``within`` on a ``refresh`` is the time in which the messages of one zone share a GET in each tab.

.. code-block:: python
   :caption: rooms/realtime.py

   from next.partial import Patches
   from next.realtime import publish

   def announce_visit() -> None:
       publish("visitors", Patches(None).refresh(zone="visitors", within="1s"))

The first message sends its GET at once, and the window runs from that GET.
The messages that arrive inside it wait for its end and share one GET, so the last one is never lost.
A ``refresh`` without ``within`` goes at once, takes the waiting one along, and starts the window anew.
When the messages of one zone name different windows, the shortest one still waiting counts.
A window longer than the slowest streamed component of the zone lets that component fill before the next GET replaces it.

``within`` takes text with a unit, such as ``"1s"``, ``"1.5s"``, or ``"500ms"``, from one millisecond up to one day.
Any other value, a number included, raises :class:`~next.errors.DurationError` at the call.
``Next.partial.refresh(zone, { within })`` takes the same text in a script and throws a ``TypeError`` for any other value.
The window belongs to the tab, so the broker still delivers every message, and a resync takes no window.

Lower the cost
~~~~~~~~~~~~~~

These choices lower the cost.

- Publish once per change set, after a bulk update rather than once per row.
- Give the ``refresh`` of a busy topic a ``within`` window.
- Give a topic the narrowest audience, such as one room rather than every room, so a publication reaches only the pages that show the change.
- Refresh the smallest zone that shows the change.
- Return ``None`` from ``transform`` for a subscriber whose page the change does not touch, which costs it a ``next-skip`` frame and no GET.
- Publish an ``event`` that carries the data itself when every subscriber may see it, and update the page from a listener, which costs no GET.

``ROUTER["SHED"]`` names the backend that answers a zone read ``429`` with ``Retry-After`` before it renders and sends ``zone_shed``.
The default ``LoadShed`` sheds while the boundary job queue is behind, see :doc:`/content/deployment/boundaries`.
A project without deferred boundaries names its own ``ZoneShed`` subclass to shed by another measure, see :ref:`ref-router`.
:ref:`deployment-capacity` lists the signals that show this load.

Replay after a reconnect
------------------------

The shipped brokers keep the newest messages of each topic in a bounded log, sized by ``NEXT_FRAMEWORK['REALTIME']['REPLAY']``.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "REALTIME": {
           "REPLAY": {"SIZE": 100, "TTL": 300},
       },
   }

``SIZE`` caps the messages kept per topic and ``TTL`` is how many seconds the log lives after the last publication on the topic.
``SIZE`` set to ``0`` turns the log off, so every reconnect resynchronises.

A reconnecting stream subscribes, reads the topic positions, and sends the messages its cursor missed up to those positions before ``hello``.
Replayed messages pass through the subscriber transform and the access check like live ones.
A topic replays only when the log holds every message from the cursor to the current position in the same epoch.
A trimmed or expired log, a broker restart, and a new epoch replay nothing for that topic, and ``hello`` then shows the gap so the client resynchronises its zones.

A WebSocket client sends its cursor in the ``sub`` frame on every reconnect.
An SSE stream over one topic tags ``hello`` and each message and ``skip`` frame with an ``id`` that a reader sends back as ``Last-Event-ID`` when it returns.
An SSE request may also name its cursor for every topic in the ``X-Next-Cursor`` header, as the client runtime does, and the header goes ahead of the ``id``.
A stream over several topics carries no ``id``, so a reader without the header resumes through the resync alone.
:doc:`/content/ref/realtime` describes the order, the id format, and the override points.

An event is not state
~~~~~~~~~~~~~~~~~~~~~

Replay is a bounded best-effort catch-up, not a record of what happened.
The log forgets messages past ``SIZE`` and ``TTL``, a broker restart drops it, and the at-most-once rule still holds for a live subscriber whose queue overflows.
Build pages so that a topic event only says that state may have changed, and let ``hello`` and the zone GET it triggers stay the source of truth.
A page that renders correctly after a resync renders correctly after any replay too.

Known limitations
~~~~~~~~~~~~~~~~~

The browser client closes its streams while the tab is hidden and opens them again on return.
A WebSocket closes after a brief drain, once the tunneled requests and acknowledged ``up`` frames already sent on it get their replies.
A page loaded in a hidden tab opens its streams on the first show.
A reopened stream names the position it reached, so the log replays what the tab missed where it still holds it.
The ``hello`` of the reopened stream decides whether the zones are stale, and an unchanged position of a published topic sends no GET.
A topic idle past ``REPLAY["TTL"]`` reads as never published, so its position cannot tell what a tab hidden for three seconds or more missed, and that tab re-fetches its zones.
Content that changes without a publication does not refresh on return, and such a zone polls with ``poll=``.

.. _topics-realtime-presence:

Presence
--------

Presence tells a page who is watching a topic.
A stream that opts in is recorded on its topics while it is open, and the broker publishes the live attendance as an ordinary topic message.
Pass ``presence=True`` for a counter, or pass an ``identify`` callable or its dotted path as ``presence`` for a list of members.

.. code-block:: python
   :caption: rooms/pages/rooms/[slug:code]/stream/page.py

   from django.http import HttpRequest

   from next.realtime import TopicStream
   from next.urls import DUrl

   def render(request: HttpRequest, code: DUrl[str]) -> TopicStream:
       return TopicStream(request, f"room:{code}", presence=True)

Every attendance snapshot of the topic reaches the page as the ``next:presence`` event, and the page subscribes to it like to any topic event.

.. code-block:: javascript
   :caption: rooms/static/rooms/online.js

   Next.partial.stream.on("room:42", "next:presence", (detail) => {
     document.querySelector("#online").textContent = detail.count;
   });

The detail always holds ``count``.
It holds ``members`` only in the member mode.
It also needs at least one identified member and a ``SIZE`` above ``0``, so a page reads it as ``detail.members ?? []``.
The client needs no new code, because the event is a plain ``event`` operation.

A snapshot is not an ordinary publication.
It travels unnumbered, so it takes no ``seq``, never enters the replay log, and skips the subscriber ``transform``, which therefore cannot hide or edit it for one user.
A reconnecting page receives the current snapshot right after ``hello`` instead of a replayed one.
The access check still gates the stream, so a subscriber that loses its grant stops receiving snapshots with everything else.

Members and privacy
~~~~~~~~~~~~~~~~~~~

``identify(user, topic, subject)`` returns a mapping of JSON values that describes the user to the other subscribers, or ``None`` to attend without a description.
It runs once per topic when the connection opens, with the session user of the request, and under ASGI it runs on the shared worker pool, so it may query the database.
``subject`` is the opaque id of the browser's user or visitor, the same string ``Upstream.subject`` holds, so an anonymous visitor can be named too.
It stays the same across reconnects and on every transport, and under ``SignedCookieBinding`` a guest keeps the visitor cookie's subject across reloads.
It is empty when the request carries no session or visitor cookie, and an ``identify`` that takes only ``(user, topic)`` is called without the subject.

.. code-block:: python
   :caption: rooms/presence.py

   from collections.abc import Mapping

   def identify(user, topic: str, subject: str) -> Mapping[str, object] | None:
       if user.is_authenticated:
           return {"handle": user.username, "name": user.get_full_name()}
       if not subject:
           return None
       return {"handle": subject[:4], "name": f"Guest {subject[:4]}"}

.. code-block:: python
   :caption: rooms/pages/rooms/[slug:code]/stream/page.py

   from django.http import HttpRequest

   from next.realtime import TopicStream
   from next.urls import DUrl

   def render(request: HttpRequest, code: DUrl[str]) -> TopicStream:
       return TopicStream(request, f"room:{code}", presence="rooms.presence.identify")

Privacy rests on the rules that follow, because no transform touches a snapshot.
The ``members`` list reaches only subscribers that identify their own members, and the stream cuts it from every ``next:presence`` event it sends to any other subscriber, a counter stream or one without presence alike.
Whatever ``identify`` returns is exactly what those identifying subscribers see, so it is the privacy boundary of presence.
Return only what each watcher may see of the others, and leave out e-mail addresses, primary keys, and anything private.
A stream with ``presence=True`` sends no data about people, only a number.

The mapping needs string keys and JSON values, and its compact JSON may not exceed ``REALTIME['PRESENCE']['MEMBER_BYTES']`` bytes.
A larger or non-JSON member raises ``InvalidMemberError`` when the connection joins.

How the count is made
~~~~~~~~~~~~~~~~~~~~~

The member mode counts unique participants.
The canonical JSON of the mapping, with sorted keys, is the identity of a member, so two tabs of one user that return an equal mapping are one member and show once.
Two different people who return the same mapping merge too, so add a distinguishing public key such as a handle when names can repeat.
A connection whose ``identify`` returned ``None`` counts alone.
The counter mode counts connections, so two tabs of one user count twice.
A topic that mixes member and counter streams adds their counters.

``REALTIME['PRESENCE']['SIZE']`` caps how many members one event lists, ``100`` by default, and the ``count`` stays exact beyond it.
A ``SIZE`` of ``0`` sends the count alone.
Members are listed in the order of their first join, and a member that leaves entirely and comes back joins the end of the list.

The coalescing window
~~~~~~~~~~~~~~~~~~~~~

A change in the attendance does not publish at once.
The first change claims a window of ``REALTIME['PRESENCE']['WINDOW']`` seconds, one second by default, and the broker publishes one snapshot of the attendance when the window closes.
Every change inside the window joins that snapshot, so a crowd that opens a page together produces one event instead of one per person.
A new connection always claims a window, because it needs the snapshot to learn the starting state, even when its member is already present through another tab.
A connection that leaves, or expires, claims one only when its member goes away entirely.
When the last connection of a topic leaves while another process holds the window, the leaving process schedules the snapshot for the moment that window closes, so the final count arrives even if the holder died.

A page that must show the count on first paint reads it on the server with ``presence(topic)``, or ``await apresence(topic)`` in async code.
Both return a ``Presence`` snapshot and raise ``ImproperlyConfigured`` on a broker without presence.

Crashed connections
~~~~~~~~~~~~~~~~~~~

An open connection refreshes its record once per heartbeat, and the record lives three heartbeat intervals unless an ``Attendance`` subclass sets another ``ttl_heartbeats``.
A refresh the broker refuses is logged and leaves the stream open, and the next heartbeat tries again.
A process that dies without a goodbye therefore drops out of the attendance after at most three intervals, 75 seconds at the default heartbeat.
Any later join, refresh, or leave on the topic prunes the expired records and publishes the new snapshot.
A read through ``presence(topic)`` never counts an expired record.

Presence needs a broker that implements ``PresenceBroker``.
``MemoryBroker`` and ``RedisBroker`` do, and a stream that asks for presence on another broker fails to start.
Over WebSocket the ``identify`` callable travels in the signed ticket as a dotted path, so a callable without an importable path, such as a lambda, answers the negotiation with ``406`` and ``reason`` set to ``presence``, and the stream stays on SSE.
:doc:`/content/ref/realtime` carries the contract and :doc:`/content/ref/settings` the limits.

Listen to topic events
----------------------

Applications can listen to a topic event without adding transport metadata to its detail.

.. code-block:: javascript
   :caption: rooms/static/rooms/phase.js

   Next.partial.stream.on("room:42", "room:phase", (detail, meta) => {
     console.log(detail.deadline, meta.epoch, meta.seq);
   });

A ``next:presence`` event carries no position, so its ``meta.seq`` is ``undefined`` and its ``meta.epoch`` is an empty string.
``Next.partial.stream.meta()`` is available during synchronous event delivery.
``stream.now()`` estimates server epoch time in milliseconds.
``stream.offset()`` returns the median of the last five server clock samples.
The global event detail stays exactly as published.

.. _topics-realtime-upstream:

Upstream events
---------------

A topic stream is one-way by default, so the page learns what the server publishes and tells the server nothing back.
Upstream events let a page send a small event to the server over the WebSocket it already holds.
Typing indicators, cursor positions, and "I pulled this card" signals fit, because they are ephemeral and do not deserve an HTTP request and a database write.
Over SSE there is no upstream channel, so a page treats an upstream event as an optional enhancement.

Register a handler
~~~~~~~~~~~~~~~~~~

``@on(pattern, name)`` from ``next.realtime`` registers a synchronous or asynchronous function for the events called ``name`` on the topics ``pattern`` matches.
The function takes one ``Upstream`` argument.

.. code-block:: python
   :caption: rooms/realtime.py

   from next.partial import Patches
   from next.realtime import Upstream, apublish, on

   @on("room:{code}", "typing")
   async def typing(upstream: Upstream) -> None:
       who = str(upstream.user)
       await apublish(upstream.topic, Patches(None).event("room:typing", {"who": who}))

``pattern`` is a topic name in which a ``{placeholder}`` stands for exactly one segment of letters, digits, ``_``, and ``-``.
A placeholder never crosses a colon or a dot, so ``room:{code}`` matches ``room:42`` and not ``room:42:chat``.
The matched values reach the handler as the read-only mapping ``upstream.params``, here ``{"code": "42"}``.
A pattern without placeholders matches one topic.
When several patterns match, the one with the fewest placeholders wins, then the one registered first.
A pattern may not start with ``next:`` and a name is 1 to 100 topic characters.
``manage.py check`` reports a pattern or a name that can never match.

``Upstream`` is a frozen dataclass with these fields.

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Field
     - Value
   * - ``topic``
     - The topic the event arrived on, always one of the topics in the connection's ticket.
   * - ``name``
     - The event name.
   * - ``data``
     - The decoded JSON the page sent, untrusted like any request input.
   * - ``user``
     - The user of the session behind the connection, possibly anonymous.
   * - ``subject``
     - An opaque id of the identity behind the connection, stable across its reconnects and empty when the credential proves none.
       It is a keyed digest and never the session key, because a handler never sees the credential of the socket.
       It changes when ``SECRET_KEY`` rotates, and under ``SessionBinding`` it follows the session rather than the user, so a new login yields a new one.
   * - ``connection``
     - An identifier of the sending connection, the same id the WebSocket ``hello`` frame carries in ``connection``.
       `Drop your own echo`_ shows how a handler uses it.
   * - ``params``
     - What the placeholders of the pattern matched.

A synchronous handler runs on a thread pool of its own and may use the ORM.
An asynchronous handler runs on the event loop.
On a WebSocket the queries of every async handler and async transform share one thread and one database connection of the process, so a synchronous one is the better choice for code that queries.
A handler returns nothing, and an exception it raises is logged and reaches the sender as a failed acknowledgment.
The ``upstream_received`` signal fires before each handler runs, with the handler as its sender, and ``upstream_rejected`` fires for an event refused before a handler finished.
``stream_subscribed``, ``stream_unsubscribed``, and ``message_published`` report the life of every stream and publication, see :ref:`ref-signals-stream-lifecycle`.

Discovery
~~~~~~~~~

The ``next`` application imports the ``realtime`` module of every installed application outside Django and next.dj at startup, after every ``forms.py`` and before any ``signals.py``, the way Django's admin finds ``admin.py``, so handlers register by being defined there.
``NEXT_FRAMEWORK["REALTIME"]["HANDLERS"]`` replaces that search with an explicit list of dotted module names, and an empty list imports nothing.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "REALTIME": {
           "HANDLERS": ["rooms.realtime", "chat.events"],
       },
   }

Registering a second function under the same pattern and name is reported by ``manage.py check``, and only the first one runs.
A function counts as itself only at the same file, first line, and qualified name, so a reload that keeps the ``def`` in place replaces its own entry without the report, and a reload that moves the ``def`` is reported.
:doc:`/content/ref/settings` lists the keys and :doc:`/content/ref/system-checks` the check ids.

What a handler may rely on
~~~~~~~~~~~~~~~~~~~~~~~~~~

An event reaches a handler only on a topic of the ticket that the page's own stream request issued, so a page cannot address a topic it was never granted.
The ``authorize`` callback of the stream applies to upstream events too.
Its recheck is throttled to once per heartbeat interval, so a revoked grant stops upstream events within one heartbeat.
A refused recheck acknowledges the frame as ``denied`` and closes the socket like any other refusal.
While the recheck gets no answer and the last grant stands, the frame is acknowledged as ``internal`` and reaches no handler.
A handler still validates ``data`` and checks what the user may do, because the grant says only that the user may watch the topic.

Each connection draws a token per frame from one bucket, and ``REALTIME["UPSTREAM"]`` sets the rate, the frame size, the handlers running at once, and the handler time, see the limits of :ref:`ref-realtime-protocol`.
``hello`` carries the handler timeout as ``upstream.timeout``, so the client waits for an ``ack`` as long as the server lets the handler run.
A frame over the budget is refused with ``limit``, and three refusals in a row close the socket with ``4429``.
A timeout does not interrupt a synchronous handler, so the side effects of a handler acknowledged as ``timeout`` may still land.
Long work belongs in an asynchronous handler, whose timeout cancels it, or in a task queue the handler hands the work to.

What the framework does not cap
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Frame size, frame count, upstream rate, and tunnel limits apply per connection.
``REALTIME['CONNECTIONS']`` caps the WebSockets one process serves through ``MAX``, no cap by default, and paces handshakes through ``RATE`` and ``BURST``.
A socket past either bound gets a ``busy`` frame with a jittered ``retry`` delay and closes with ``1013``.

SSE streams and connections per user or address are not capped by next.dj.
The proxy, the operating system limit on open file descriptors, and the connection limit of the broker own that bound.
See :doc:`/content/security/realtime` and :doc:`/content/deployment/wsgi-asgi`.

Send from the page
~~~~~~~~~~~~~~~~~~

``Next.partial.stream.send(topic, name, data, options?)`` returns a promise of a boolean.

.. code-block:: javascript
   :caption: rooms/static/rooms/typing.js

   const input = document.querySelector("#message");
   let last = 0;

   input.addEventListener("input", () => {
     const now = Date.now();
     if (now - last < 400) return;
     last = now;
     Next.partial.stream.send("room:42", "typing", { typing: true }, { ack: false });
   });

   Next.partial.stream.on("room:42", "room:typing", (detail) => {
     document.querySelector("#typing").textContent = `${detail.who} is typing`;
   });

By default the frame carries an id and the promise resolves to ``true`` when the handler ran to completion.
It resolves to ``false`` when the handler is missing or failed, the bucket was empty, the topic is not open on a socket, no acknowledgment arrived within the ``upstream.timeout`` of ``hello`` plus a short margin, or the socket dropped first.
``{ack: false}`` sends the frame without an id and resolves to ``true`` as soon as it is queued, which suits events whose loss is harmless.
A page on SSE has no WebSocket, so the promise resolves to ``false`` and nothing is sent.
A frame over the ``upstream.frame`` limit of ``hello``, 16 KiB by default, resolves to ``false`` as well.

Drop your own echo
~~~~~~~~~~~~~~~~~~

A publication reaches every subscriber of the topic, the sending tab included.
The WebSocket ``hello`` names the socket in ``connection``, the same id a handler reads from ``upstream.connection``, so a handler copies it into what it publishes and the sender skips the event.
The id names one socket only and reveals nothing about the session or the user.

.. code-block:: python
   :caption: rooms/realtime.py

   from next.partial import Patches
   from next.realtime import Upstream, apublish, on

   @on("room:{code}", "typing")
   async def typing(upstream: Upstream) -> None:
       detail = {"who": str(upstream.user), "from": upstream.connection}
       await apublish(upstream.topic, Patches(None).event("room:typing", detail))

.. code-block:: javascript
   :caption: rooms/static/rooms/typing.js

   Next.partial.stream.on("room:42", "room:typing", (detail) => {
     if (detail.from === Next.partial.stream.meta()?.connection) return;
     document.querySelector("#typing").textContent = `${detail.who} is typing`;
   });

Each tab and each reconnect gets its own id, so a second tab of the same user still sees the event.

.. _topics-realtime-tunnel:

Form actions over WebSocket
---------------------------

A page that already holds a WebSocket can submit its forms through it instead of opening an HTTP request each time.
The client sends the request as an ``http`` frame.
The server runs it through the same ASGI application that serves HTTP.
Middleware, CSRF, sessions, and the action's guards run as they do for a browser request.
The reply goes back as a frame, and the page applies the envelope it carries exactly as it applies a fetched one.

The tunnel is opt-in per action.

.. code-block:: python
   :caption: rooms/pages/rooms/[slug:code]/page.py

   from django.http import HttpRequest
   from rooms.models import ChatMessage

   from next.forms import CharField, Form, redirect_back

   class MessageForm(Form):
       body = CharField()

       class Meta:
           transport = "any"

       def on_valid(self, request: HttpRequest):
           ChatMessage.objects.create(body=self.cleaned_data["body"])
           return redirect_back(request)

The default is ``"http"``.
``@action(..., transport="any")`` sets the flag for a form-less action, and a ``FormWizard`` sets ``Meta.transport`` like a form, see :doc:`/content/topics/forms/actions`.
The ``{% form %}`` tag marks an opted-in form with ``data-next-transport="any"``, and the client sends only marked submissions through the socket.
An unknown value registers the action for HTTP alone, and ``manage.py check`` reports it.

What goes through the tunnel
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The tunnel carries a ``POST`` with a ``application/x-www-form-urlencoded`` or JSON body.
The request is built from the handshake of the socket, so the cookies, host, origin, and proxy headers are the ones the browser sent when the socket opened.
The page contributes only ``content-type``, ``accept``, the CSRF header, and ``x-next-*`` headers.
A request that carries any other header goes by ``fetch`` instead.

These requests go by ``fetch`` and never reach the socket.

- A multipart body, so every upload.
  The tunnel takes text only.
- A request while no socket is open, such as on a page served over SSE.
- A body over the 64 KiB frame limit.
- A request to an action that did not opt in.
  The server answers ``421`` with ``X-Next-Transport: http`` before any guard runs, nothing executes, and the client repeats the same request over ``fetch``.

The reply is the response Django produced, except for ``Set-Cookie``, because a script cannot apply a cookie that came through a frame.
A cookie that repeats a request cookie with the same value is dropped silently.
That covers the CSRF cookie that ``{% form %}`` re-emits and a session cookie that saves unchanged.
Any other ``Set-Cookie`` replaces the reply with the ``http_only`` refusal.
That covers a new cookie, a changed value, a deletion, a message stored in a cookie, and a language cookie, and the action has already run by then.

A login, a logout, or any other rotation or flush of the session is refused earlier, when the action calls ``cycle_key()`` or ``flush()`` on ``request.session``.
The call raises before the session store writes, so the stored session and its signed-in user stay intact, and the reply is ``http_only`` as well.
A tunneled action runs in the transaction of the action, so the refusal rolls back the database work done before the rotation, that of a ``user_logged_out`` receiver included.
An action that runs without a transaction, under ``TRANSACTIONS["UNSAFE"] = False`` or with ``@action(atomic=False)``, keeps that work.

On ``http_only`` the client fires ``partial:error`` of kind ``undelivered`` with the reason ``http_only`` and then reloads the page, so the post is not repeated and the page shows the state the server holds.
A page the visitor has opened since stays, see :ref:`topics-router-browser-leads`.
The event cannot be cancelled, and its listeners run before the reload.
The other refusals that may follow a run, a dropped socket, and a client timeout fire ``undelivered`` without a reload, so a listener reads the state again rather than resending.
A form whose answer a dropped socket lost goes out once more over ``fetch`` first where the store of the form numbers is shared, so its action runs once, see :ref:`ref-client-tunnel`.
An action whose page must not reload keeps the default ``transport="http"``, and so do login and logout.
For flashed messages, set ``MESSAGE_STORAGE`` to the session storage with a server-side session engine, and :checkcode:`next.forms.W014` flags a cookie-based storage next to an opted-in action.
The signed-cookie engine rewrites its cookie on every session write, so a tunneled action that writes to the session ends in ``http_only`` there.

The socket loads its cookies once, at the handshake.
A request that finds no CSRF cookie in them is refused with ``stale`` before it runs.
The client sends it over ``fetch`` and reconnects the socket with the fresh cookie.
The client also reconnects after it mints a new CSRF token.
A second ``stale`` on the reconnected socket makes the client stop tunneling on that connection.
When the tunnel is off, the refusal is ``disabled``, and the client stops tunneling on that connection too.
While the store of the form numbers is away, a socket that promised repeats refuses a form as ``unguarded``, and the client sends it over ``fetch``.
Both refusals mean the action did not run.
A ``403`` or ``404`` that a guard or the action raises arrives as the reply, as over HTTP, and is not repeated.
The refusals ``http_only``, ``too_big``, ``timeout``, ``encoding``, and ``internal`` mean it may have.
:doc:`/content/ref/realtime` lists every refusal with its ``retry`` flag.

``REALTIME["TUNNEL"]`` sets the limits of the tunnel.

- ``CONCURRENCY``, 4 requests at once per connection by default, and a fifth is refused with ``limit`` and sent over ``fetch``.
- ``TIMEOUT``, 30 seconds per request by default, after which the request is ended with ``http.disconnect`` and answered with ``timeout``, while a sync view keeps its slot until it returns.
- ``MAX_REPLY_BYTES``, 1 MiB for the reply body by default.

The frame bucket of `Upstream events`_ applies as well.
``REALTIME["TUNNEL"] = False`` turns the tunnel off, and every submission goes by ``fetch``.

Replace the tunnel
~~~~~~~~~~~~~~~~~~

``application()`` hands the tunnel the HTTP application it wraps.
``WebSocketApp(http_app=...)`` runs the requests through another ASGI application.
A subclass that overrides ``WebSocketApp.tunnel(scope)`` returns its own object with ``async __call__(request, *, connection)`` that answers with a ``Reply`` or a ``Refusal`` from ``next.realtime.frames`` and ``hints()`` that names the headers it keeps.
``next.realtime.tunnel.DjangoTunnel`` keeps its header lists and limits in class attributes and decides each ``Set-Cookie`` in ``cookie_allowed``, so a subclass extends them without copying the class, and the ``hello`` frame tells the client the extended header list.
The frame fields, the refusal table, and the signatures are in :doc:`/content/ref/realtime`.

Manual streams
--------------

Use ``PatchEventStream`` when an application needs a custom source.
Its source must match the server mode, a synchronous iterable under WSGI or an asynchronous iterable under ASGI.
The page view still owns access checks, and the author owns source cleanup.
A manual stream always travels over SSE, since only ``TopicStream`` answers WebSocket negotiation with a ticket.

See also
--------

.. seealso::

   :doc:`/content/ref/realtime` for the broker contract and the replay order.
   :doc:`/content/howto/write-a-broker-backend` for a custom backend with replay and presence.
   :doc:`/content/topics/partial-rendering/sse` for the underlying SSE transport.
