.. _security-realtime:

Realtime security
=================

Realtime streams, presence, WebSocket tickets, and the WebSocket tunnel each carry an access rule of their own.
This page states those rules by surface, and :doc:`overview` covers the rest of the framework.
:doc:`/content/topics/realtime` describes the features themselves.

.. contents::
   :local:
   :depth: 1

.. _security-realtime-streams:

Streams
-------

An SSE stream is a response the project returns from one of its own pages, not an endpoint the framework adds.
The authorization of that page is therefore the first gate on the stream.
Row-level access that a topic callback does not express belongs in that guarded page.

An importable ``authorize(user, topic)`` callback on ``TopicStream`` keeps protecting the stream after the page guard ran, over SSE and WebSocket alike.
Each connection rechecks its session and calls the callback at most once per heartbeat interval.
A revocation is therefore noticed within about two heartbeat intervals plus the latency of the callback.
A recheck that no database, network, or session store answers keeps the last grant for one more interval, so an outage delays a revocation by that much.
It admits nobody, since a first check without an answer, a second one in a row, and one past the deadline of the session end the stream, see :doc:`/content/ref/realtime`.

A denial ends the stream as follows.

- A topic denial ends an SSE stream with a terminal ``next-end`` frame.
- A revoked session ends an SSE stream without that frame, so the reconnect meets the page guard again.
- A denied socket closes with ``4401`` for a session problem or ``4403`` for a topic denial.

A published topic operation carries no rendered HTML.
The publisher sends a ``refresh``, and the guarded HTTP request of each subscriber renders the response for that user.

.. _security-realtime-presence:

Presence
--------

Presence puts what a visitor shows into the stream of everyone else, and ``identify`` is the privacy boundary.

- With ``presence=True`` the stream stores and sends a number only, and no data about people leaves the server.
- With an ``identify`` callable every subscriber that identifies its own members receives the whole mapping ``identify`` returns for every attendee, in the ``members`` list of the ``next:presence`` event.
- The server cuts ``members`` from the event for a stream with ``presence=True`` or without presence, over SSE and WebSocket alike.

``identify`` returns only public fields such as a display name or a handle, never an e-mail address, a primary key, or a permission.
Only a visitor who may open the stream sees the attendance, because the event passes the page guard and the ``authorize`` callback like any message.
The mapping is capped at ``REALTIME['PRESENCE']['MEMBER_BYTES']`` bytes and the list at ``REALTIME['PRESENCE']['SIZE']`` members.
Over WebSocket the ticket carries the dotted path of ``identify``, and the socket calls it with the session user of the handshake, never with a value from the client.

.. _security-realtime-tickets:

Tickets and the handshake
-------------------------

WebSocket negotiation issues a short-lived, session-bound ticket through the guarded page.
The ticket travels in the first socket frame, never in the URL, and carries the topics, the transform, and the authorizer reference of the stream.
It is signed from ``SECRET_KEY`` and stays reusable until ``REALTIME['TICKET_MAX_AGE']``, see :doc:`/content/ref/realtime`.
A stream that stable importable callbacks cannot represent falls back to SSE.
A handler sees an opaque ``subject`` digest of the identity and never the session key or another credential.

The binding of the ticket decides what a session change does to an open socket.

- The default binding needs a server-side session engine, and :checkcode:`next.realtime.W002` reports the signed-cookie engine, see :ref:`topics-realtime-signed-cookie`.
- ``SignedCookieBinding`` serves the signed-cookie engine and keeps an open socket running after logout, and :checkcode:`next.realtime.W006` reports it next to a server-side engine.
- Under the default binding the socket reads its session from the cookie without writing it, so rotating ``SECRET_KEY`` with ``SECRET_KEY_FALLBACKS`` does not log an open socket out.

The transports differ at the handshake.

- The WebSocket Origin check follows Django's CSRF rule, so the Origin names the validated ``Host`` or matches ``CSRF_TRUSTED_ORIGINS``, and a connection with no Origin is refused, see :doc:`/content/deployment/wsgi-asgi`.
- An ``allow_origin`` override that admits an Origin of ``None`` or an origin it does not trust by name lets any site open the socket as the visitor, see :ref:`howto-stream-over-websockets-origin`.
- An ``authenticate`` override that reads the identity from a proxy header trusts that header only when the proxy strips the copy the client sent and the application is reachable only through that proxy.
- The SSE GET carries no Origin check, so SSE access rests on the page guard, ``authorize=``, and SameSite cookies.
- The framework sets no CORS header, so a page on another origin cannot read either stream.
- A Content Security Policy admits both transports with ``connect-src 'self'``, see :ref:`security-csp-connections`.

.. _security-realtime-gateway:

The gateway endpoint
--------------------

The ticket introspection endpoint for gateways outside Python is off until a URLconf includes it.
It carries ``csrf_exempt`` and ``login_not_required`` and accepts only a POST with the ``REALTIME['GATEWAY_TOKEN']`` bearer, compared in constant time.
A malformed body answers ``400`` after the bearer check, and a wrong caller or an invalid ticket gets the same single ``403`` body.
See :doc:`/content/howto/stream-over-websockets`.

.. _security-realtime-tunnel:

The WebSocket tunnel
--------------------

A form action that declares ``transport="any"`` can be posted through an open WebSocket, see :ref:`topics-forms-actions-transport`.
The tunnel adds no second authorization model.
Each frame becomes an ordinary ASGI request to the same Django application, so the middleware stack, the CSRF check, sessions, authentication, and the guards of the action run as they do for HTTP.
An action that did not opt in answers ``421`` before its guards run, and the tunnel reaches only the form dispatch endpoint.

The request takes its cookies, host, origin, and proxy headers from the WebSocket handshake, and the page cannot replace them.
Cookies are frozen at the handshake, so a rotated session or CSRF token makes the reply ``stale`` and the client repeats the post over HTTP.
Every tunneled request runs the access recheck of the stream first, so a revoked session or grant closes the socket with ``4401`` or ``4403`` within one heartbeat.
A request that meets a grant no recheck confirmed does not run and is refused as ``unchecked``.

A WebSocket cannot set a cookie, so the tunnel never applies one.
Login, logout, and every action that sets its own cookie therefore keep the default ``transport="http"``.

- A reply that sets a cookie becomes the ``http_only`` refusal after the action has run.
- ``cycle_key()`` and ``flush()`` raise ``SessionRotationError``, so ``login()`` and ``logout()`` leave the stored session intact.
- :checkcode:`next.forms.W014` reports the cookie message storage, which turns a success message into ``http_only``.

.. _security-realtime-limits:

Connection limits
-----------------

The framework limits each connection and caps no number of open streams per user, address, or process.
The proxy and the Redis ``maxclients`` and pool limits own that cap, see :ref:`deployment-capacity`.
One bucket serves every frame after ``sub``, and three refusals in a row close the socket with ``4429``, which slows a flood down rather than banning the client.
Upstream events, tunneled requests, and reply bodies carry their own concurrency, time, and size limits, see :doc:`/content/ref/realtime`.
Upstream events stay inside the topics of the ticket and the access recheck, and a handler treats ``data`` as untrusted input.

See also
--------

.. seealso::

   :doc:`overview` for the security model of the whole framework.
   :doc:`/content/topics/realtime` for streams, presence, and upstream events.
   :doc:`/content/howto/stream-over-websockets` for mounting the socket and the gateway.
