"""Check codes of the realtime area."""

from typing import Final

from next.checks import CheckCode


E_REALTIME_BROKER_NOT_A_MAPPING: Final = CheckCode("next.realtime.E001")
"""`REALTIME['BROKER']` is set to something other than a mapping.

`None` counts as something other than a mapping. Leaving the key out keeps the default.
"""

E_REALTIME_REDIS_PACKAGE_MISSING: Final = CheckCode("next.realtime.E003")
"""`RedisBroker` is selected without the `redis` package installed.

Installing the `broker` extra clears it.
"""

E_REALTIME_BROKER_BACKEND_INVALID: Final = CheckCode("next.realtime.E008")
"""`REALTIME['BROKER']['BACKEND']` names no usable broker class.

The value is not an importable concrete `BrokerBackend` subclass.
"""

E_REALTIME_REDIS_HEALTH_INTERVAL_INVALID: Final = CheckCode("next.realtime.E010")
"""The `HEALTH_CHECK_INTERVAL` of `RedisBroker` is negative, infinite or not a number.

Zero is accepted and turns the client-side health check off.
"""

E_REALTIME_REDIS_CLIENT_INVALID: Final = CheckCode("next.realtime.E011")
"""The `CLIENT` option of `RedisBroker` is no string-keyed mapping or disables decoding.

It is not a mapping with string keys, or it sets `decode_responses` to anything but
`True`. The broker reads text and forces that flag, so it rejects the option.
"""

E_REALTIME_REPLAY_SIZE_INVALID: Final = CheckCode("next.realtime.E013")
"""`NEXT_FRAMEWORK['REALTIME']['REPLAY']['SIZE']` is not an integer from `0` to `10000`.

A boolean, a float, a negative number, and anything above `10000` all fail it, and `0`
turns the replay log off. The cap bounds the tail of the log one replay may read.
"""

E_REALTIME_REPLAY_TTL_INVALID: Final = CheckCode("next.realtime.E014")
"""`REALTIME['REPLAY']['TTL']` is not a positive number of seconds up to a year.

The cap is `31536000` seconds. A boolean, a string, zero, a negative value, `inf`,
`nan`, and anything above a year all fail it, and the cap keeps the Redis `PEXPIRE`
milliseconds far inside what Redis accepts.
"""

E_REALTIME_REPLAY_NOT_A_MAPPING: Final = CheckCode("next.realtime.E015")
"""`NEXT_FRAMEWORK['REALTIME']['REPLAY']` is set to something other than a mapping.

Leaving the key out keeps the default window.
"""

E_REALTIME_REDIS_PREFIX_INVALID: Final = CheckCode("next.realtime.E016")
"""The `PREFIX` option of `RedisBroker` lacks a non-colon character or holds `{` or `}`.

A value that is not a string fails too. A brace moves the Redis Cluster hash tag off the
topic name, so the keys one script touches no longer share a slot.
"""

E_REALTIME_PRESENCE_NOT_A_MAPPING: Final = CheckCode("next.realtime.E017")
"""`NEXT_FRAMEWORK['REALTIME']['PRESENCE']` is set to something other than a mapping.

Leaving the key out keeps the default limits.
"""

E_REALTIME_PRESENCE_WINDOW_INVALID: Final = CheckCode("next.realtime.E018")
"""`REALTIME['PRESENCE']['WINDOW']` is not a positive number of seconds up to `60`.

The window coalesces every join and leave on a topic into one `next:presence` event.
"""

E_REALTIME_PRESENCE_SIZE_INVALID: Final = CheckCode("next.realtime.E019")
"""`REALTIME['PRESENCE']['SIZE']` is not an integer from `0` to `1000`.

It caps the members one `next:presence` event lists, the count stays exact, and `0`
sends the count alone with no member list.
"""

E_REALTIME_PRESENCE_MEMBER_BYTES_INVALID: Final = CheckCode("next.realtime.E020")
"""`REALTIME['PRESENCE']['MEMBER_BYTES']` is not an integer from `1` to `4096`.

It caps the compact JSON of one member, and a join past it raises `InvalidMemberError`.
"""

E_REALTIME_HANDLER_PATTERN_INVALID: Final = CheckCode("next.realtime.E022")
"""An `@on` handler names a topic pattern or an event name that can never match.

A pattern is at most 200 characters long and holds topic characters and distinct
`{name}` placeholders outside the `next:` prefix, and the literal between two
placeholders holds a `:` or a `.`, so `dm:{a}-{b}` is refused as ambiguous. An event
name holds 1 to 100 topic characters only.
"""

E_REALTIME_HANDLER_DUPLICATE: Final = CheckCode("next.realtime.E023")
"""Two different handlers register `@on` for the same topic pattern and event name.

Only the first one runs. A function counts as itself only at the same file, first line,
and qualified name, so a reload that keeps the `def` in place replaces the handler
without the error, and a reload that moves the `def` reports `next.realtime.E023`. A
decorator with `functools.wraps` is looked through, so two handlers it wraps stay apart,
and a wrapper without it is told apart only by identity.
"""

E_REALTIME_UPSTREAM_NOT_A_MAPPING: Final = CheckCode("next.realtime.E024")
"""`NEXT_FRAMEWORK['REALTIME']['UPSTREAM']` is not a mapping."""

E_REALTIME_UPSTREAM_RATE_INVALID: Final = CheckCode("next.realtime.E025")
"""`REALTIME['UPSTREAM']['RATE']` is not a positive rate up to `1000` frames a second.

The rate refills the token bucket that every frame of a connection after `sub` draws
from, `pong` and unsupported frames included.
"""

E_REALTIME_UPSTREAM_BURST_INVALID: Final = CheckCode("next.realtime.E026")
"""`REALTIME['UPSTREAM']['BURST']` is not an integer from `1` to `1000`.

The burst is the token bucket size, the frames a fresh connection may send at once.
"""

E_REALTIME_UPSTREAM_MAX_BYTES_INVALID: Final = CheckCode("next.realtime.E027")
"""`REALTIME['UPSTREAM']['MAX_BYTES']` is not an integer from `1` to `65536`.

It caps the UTF-8 bytes of one `up` frame as it arrives.
"""

E_REALTIME_TUNNEL_INVALID: Final = CheckCode("next.realtime.E028")
"""`NEXT_FRAMEWORK['REALTIME']['TUNNEL']` is neither `False` nor a mapping."""

E_REALTIME_TUNNEL_CONCURRENCY_INVALID: Final = CheckCode("next.realtime.E029")
"""`REALTIME['TUNNEL']['CONCURRENCY']` is not an integer from `1` to `64`."""

E_REALTIME_TUNNEL_TIMEOUT_INVALID: Final = CheckCode("next.realtime.E030")
"""`REALTIME['TUNNEL']['TIMEOUT']` is not a positive number of seconds up to `600`."""

E_REALTIME_TUNNEL_MAX_REPLY_BYTES_INVALID: Final = CheckCode("next.realtime.E031")
"""`REALTIME['TUNNEL']['MAX_REPLY_BYTES']` is not an integer from `1` to `67108864`."""

E_REALTIME_UPSTREAM_CONCURRENCY_INVALID: Final = CheckCode("next.realtime.E032")
"""`REALTIME['UPSTREAM']['CONCURRENCY']` is not an integer from `1` to `64`.

It caps the `up` events of one connection that run at once.
"""

E_REALTIME_UPSTREAM_TIMEOUT_INVALID: Final = CheckCode("next.realtime.E033")
"""`REALTIME['UPSTREAM']['TIMEOUT']` is not a positive number of seconds up to `600`.

It bounds how long one `up` event waits for its handler.
"""

E_REALTIME_TICKET_BINDING_INVALID: Final = CheckCode("next.realtime.E034")
"""`REALTIME['TICKET_BINDING']` names no importable concrete `TicketBinding` subclass.

The value must be the dotted path of such a class.
"""

E_REALTIME_REDIS_URL_INVALID: Final = CheckCode("next.realtime.E035")
"""The `URL` option of `RedisBroker` is no `redis://`, `rediss://` or `unix://` URL.

A port that is not a number from 1 to 65535 fails too, which is how a `/` or a `#` left
unescaped in the password reads. The report never quotes the value, as it may hold one.
"""

E_REALTIME_REDIS_SUBSCRIBE_MAX_INVALID: Final = CheckCode("next.realtime.E036")
"""The `SUBSCRIBE_MAX_CONNECTIONS` option of `RedisBroker` is not a positive integer.

The check reports what the broker would raise as `ImproperlyConfigured` when built.
"""

E_REALTIME_BROKER_OPTIONS_NOT_A_MAPPING: Final = CheckCode("next.realtime.E037")
"""`NEXT_FRAMEWORK['REALTIME']['BROKER']['OPTIONS']` is not a mapping."""

E_REALTIME_TRANSPORTS_INVALID: Final = CheckCode("next.realtime.E038")
"""`REALTIME['TRANSPORTS']` is no unique non-empty list or tuple of transports.

The transports are `'sse'` and `'ws'`.
"""

E_REALTIME_TICKET_MAX_AGE_INVALID: Final = CheckCode("next.realtime.E039")
"""`REALTIME['TICKET_MAX_AGE']` is not an integer from 1 to 600 seconds.

The setting is the WebSocket ticket lifetime.
"""

E_REALTIME_WS_PATH_INVALID: Final = CheckCode("next.realtime.E040")
"""`REALTIME['WS_PATH']` is not absolute or includes a query or fragment.

The setting is the WebSocket path.
"""

E_REALTIME_HEARTBEAT_INVALID: Final = CheckCode("next.realtime.E041")
"""`REALTIME['HEARTBEAT']` is not a positive finite number of seconds.

The setting is the WebSocket ping interval. An SSE stream takes its heartbeat from the
`HEARTBEAT_SECONDS` option of the partial backend instead. A boolean, a string, zero, a
negative value, `inf` and `nan` all fail it.
"""

E_REALTIME_INTROSPECTION_TOKEN_MISSING: Final = CheckCode("next.realtime.E042")
"""The ticket introspection endpoint is routed with no `GATEWAY_TOKEN`.

The endpoint uses its stock caller check, and `REALTIME['GATEWAY_TOKEN']` is no
non-empty string. `None` refuses every gateway, and any other value raises at the first
call. Each served URLconf is read, and the message names it when the project serves
several. A long random token, or an `authorize` overridden in a subclass, clears it.
"""

E_REALTIME_HANDLERS_INVALID: Final = CheckCode("next.realtime.E043")
"""`REALTIME['HANDLERS']` is neither `None` nor a list of dotted module names.

`None` imports the `realtime` module of every installed app, a list imports only the
modules it names, and an empty list imports none.
"""

E_REALTIME_BROKER_QUEUE_SIZE_INVALID: Final = CheckCode("next.realtime.E044")
"""The `QUEUE_SIZE` option of a built-in broker is not a positive integer.

The option is `NEXT_FRAMEWORK['REALTIME']['BROKER']['OPTIONS']['QUEUE_SIZE']`, which
`MemoryBroker` and `RedisBroker` both read. It bounds each stream's queue on its event
loop's hub, and a full queue drops its oldest message and sends `message_dropped`.
"""

E_REALTIME_HANDLER_POOL_INVALID: Final = CheckCode("next.realtime.E045")
"""`REALTIME['HANDLER_POOL']` is not a mapping of a valid `SIZE` and `SHARE`.

Each key is `None` for its default or an integer from `1` to `1024`, and no other key
is allowed. `SIZE` counts the threads sync upstream handlers run on, `SHARE` caps the
threads one connection holds at once.
"""

E_REALTIME_WORKER_POOL_INVALID: Final = CheckCode("next.realtime.E046")
"""`REALTIME['WORKER_POOL']` is not a mapping of a valid `SIZE`.

`SIZE` is `None` for the default or an integer from `1` to `1024`, and no other key is
allowed. The pool runs WebSocket handshakes, access rechecks, identify and transforms.
"""

E_REALTIME_CONNECTIONS_INVALID: Final = CheckCode("next.realtime.E047")
"""`REALTIME['CONNECTIONS']` holds a key or a value out of range.

`MAX` is `None` or an integer from `1` to `10000000`, `RATE` a positive number of
handshakes a second and `BURST` an integer from `1`, both up to `100000`, `RECONNECT`
a positive number of seconds up to `3600`. No other key is allowed.
"""

W_REALTIME_SESSION_BINDING_NO_MIDDLEWARE: Final = CheckCode("next.realtime.W001")
"""The WebSocket transport is on with `SessionBinding` and no `SessionMiddleware`.

`TICKET_BINDING` is `SessionBinding` or a subclass of it and `MIDDLEWARE` lists no
`SessionMiddleware`, so every negotiation answers `503`. `SignedCookieBinding` binds a
visitor without the middleware, and a custom binding answers for its own requirements,
so neither raises it. `manage.py check` raises it only when `REALTIME['TRANSPORTS']`
lists `ws`, while a `WebSocketApp` always logs it when it is created.
"""

W_REALTIME_SESSION_BINDING_SIGNED_ENGINE: Final = CheckCode("next.realtime.W002")
"""The WebSocket transport is on with signed-cookie sessions and `SessionBinding`.

`SESSION_ENGINE` is the signed-cookie engine and `TICKET_BINDING` is `SessionBinding` or
a subclass of it. That engine has no session key on a first visit and re-signs the key
on every session save, so negotiation answers `503` or the handshake cookie stops
matching the ticket and the socket closes with `4401`. Setting `TICKET_BINDING` to
`next.realtime.SignedCookieBinding`, or switching to the `db`, `cache`, `cached_db` or
`file` engine, clears it. A signed cookie still outlives logout until
`SESSION_COOKIE_AGE`, and only a password change or an inactive user revokes it.
`manage.py check` raises it only when `REALTIME['TRANSPORTS']` lists `ws`, while a
`WebSocketApp` always logs it when it is created.
"""

W_REALTIME_REPLAY_BROKER_UNAWARE: Final = CheckCode("next.realtime.W003")
"""`REALTIME['REPLAY']['SIZE']` is above zero but the broker is no `ReplayingBroker`.

The configured broker class is no `ReplayingBroker`, so every reconnect resynchronises
from `hello`. Implementing `replay` and `areplay`, or setting `SIZE` to `0`, clears it.
"""

W_REALTIME_PRESENCE_BROKER_UNAWARE: Final = CheckCode("next.realtime.W004")
"""`REALTIME['PRESENCE']` is set but the configured broker is no `PresenceBroker`.

Every stream that asks for presence then fails to start. Implementing `PresenceBroker`
on the broker, or dropping `PRESENCE`, clears it.
"""

W_REALTIME_TUNNEL_ORIGIN_UNTRUSTED: Final = CheckCode("next.realtime.W005")
"""A `WebSocketApp` origin lacks a CSRF trusted origin while the tunnel is on.

`WebSocketApp(origins=[...])` admits an origin that neither `CSRF_TRUSTED_ORIGINS` nor a
host `ALLOWED_HOSTS` names in full covers, so a form action tunneled from it may fail
the CSRF check. A `.example.com` or `*` entry does not count, since the CSRF check
compares the origin with the exact `Host` of the request. `WebSocketApp` logs it when it
is created, since `manage.py check` never sees the list. Adding the origin to
`CSRF_TRUSTED_ORIGINS`, or setting `REALTIME['TUNNEL']` to `False`, clears it.
"""

W_REALTIME_SIGNED_BINDING_SERVER_SESSION: Final = CheckCode("next.realtime.W006")
"""`SignedCookieBinding` is used with a server-side session engine.

`TICKET_BINDING` is `SignedCookieBinding` or a subclass of it while `SESSION_ENGINE` is
a server-side engine. The binding reloads a signed-in user by pk and auth hash, so an
open socket outlives logout and the expiry of the stored session. Setting
`TICKET_BINDING` to `next.realtime.SessionBinding`, which rechecks the stored session,
clears it. `manage.py check` raises it only when `REALTIME['TRANSPORTS']` lists `ws`,
while a `WebSocketApp` always logs it when it is created.
"""

W_REALTIME_BROKER_PROCESS_LOCAL: Final = CheckCode("next.realtime.W007")
"""The broker is `MemoryBroker`, which is process-local, and realtime is in use.

The configured broker class is `MemoryBroker` or a subclass of it. Realtime is in use
when `NEXT_FRAMEWORK` sets a non-empty `REALTIME` mapping, an `@on` handler is
registered, a served URLconf routes the ticket introspection view, or a routed `page.py`
holds a `TopicStream`. A project that never touches realtime gets no warning. With
several workers or hosts a publish reaches only its own process. The check carries
`deploy=True`. Selecting `next.realtime.RedisBroker` or another shared `BrokerBackend`
clears it, and a single-process deployment lists the code in `SILENCED_SYSTEM_CHECKS`.
"""

__all__ = [
    "E_REALTIME_BROKER_BACKEND_INVALID",
    "E_REALTIME_BROKER_NOT_A_MAPPING",
    "E_REALTIME_BROKER_OPTIONS_NOT_A_MAPPING",
    "E_REALTIME_BROKER_QUEUE_SIZE_INVALID",
    "E_REALTIME_CONNECTIONS_INVALID",
    "E_REALTIME_HANDLERS_INVALID",
    "E_REALTIME_HANDLER_DUPLICATE",
    "E_REALTIME_HANDLER_PATTERN_INVALID",
    "E_REALTIME_HANDLER_POOL_INVALID",
    "E_REALTIME_HEARTBEAT_INVALID",
    "E_REALTIME_INTROSPECTION_TOKEN_MISSING",
    "E_REALTIME_PRESENCE_MEMBER_BYTES_INVALID",
    "E_REALTIME_PRESENCE_NOT_A_MAPPING",
    "E_REALTIME_PRESENCE_SIZE_INVALID",
    "E_REALTIME_PRESENCE_WINDOW_INVALID",
    "E_REALTIME_REDIS_CLIENT_INVALID",
    "E_REALTIME_REDIS_HEALTH_INTERVAL_INVALID",
    "E_REALTIME_REDIS_PACKAGE_MISSING",
    "E_REALTIME_REDIS_PREFIX_INVALID",
    "E_REALTIME_REDIS_SUBSCRIBE_MAX_INVALID",
    "E_REALTIME_REDIS_URL_INVALID",
    "E_REALTIME_REPLAY_NOT_A_MAPPING",
    "E_REALTIME_REPLAY_SIZE_INVALID",
    "E_REALTIME_REPLAY_TTL_INVALID",
    "E_REALTIME_TICKET_BINDING_INVALID",
    "E_REALTIME_TICKET_MAX_AGE_INVALID",
    "E_REALTIME_TRANSPORTS_INVALID",
    "E_REALTIME_TUNNEL_CONCURRENCY_INVALID",
    "E_REALTIME_TUNNEL_INVALID",
    "E_REALTIME_TUNNEL_MAX_REPLY_BYTES_INVALID",
    "E_REALTIME_TUNNEL_TIMEOUT_INVALID",
    "E_REALTIME_UPSTREAM_BURST_INVALID",
    "E_REALTIME_UPSTREAM_CONCURRENCY_INVALID",
    "E_REALTIME_UPSTREAM_MAX_BYTES_INVALID",
    "E_REALTIME_UPSTREAM_NOT_A_MAPPING",
    "E_REALTIME_UPSTREAM_RATE_INVALID",
    "E_REALTIME_UPSTREAM_TIMEOUT_INVALID",
    "E_REALTIME_WORKER_POOL_INVALID",
    "E_REALTIME_WS_PATH_INVALID",
    "W_REALTIME_BROKER_PROCESS_LOCAL",
    "W_REALTIME_PRESENCE_BROKER_UNAWARE",
    "W_REALTIME_REPLAY_BROKER_UNAWARE",
    "W_REALTIME_SESSION_BINDING_NO_MIDDLEWARE",
    "W_REALTIME_SESSION_BINDING_SIGNED_ENGINE",
    "W_REALTIME_SIGNED_BINDING_SERVER_SESSION",
    "W_REALTIME_TUNNEL_ORIGIN_UNTRUSTED",
]
