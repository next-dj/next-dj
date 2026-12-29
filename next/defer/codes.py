"""Check codes of the defer area."""

from typing import Final

from next.checks import CheckCode


E_DEFER_SEAL_PROTECTS_NOTHING: Final = CheckCode("next.defer.E001")
"""The token `SEAL` protects nothing while `DEBUG` is off.

`NEXT_FRAMEWORK['DEFER']['TOKENS']['OPTIONS']['SEAL']` names a seal whose `protects` is
false, such as `next.testing.NoSeal`. A token sealed by nothing lets anyone load any
client-trip component with any props, so such a seal is for tests only. Naming
`SignedSeal` or `EncryptedSeal` clears it.
"""

E_BOUNDARY_OUTSIDE_MODULE: Final = CheckCode("next.defer.E002")
"""A `defer()` or `props()` declaration sits outside the module kind it is for.

A `component.defer()` or `component.props()` stands outside a `component.py` or a
`page.defer()` outside a `page.py`, so it names no component or page. A call with a
value outside its shape raises `ImproperlyConfigured` and one inside a function raises
`DeclarationOutsideModuleError` when the module runs, so neither reaches the check.
Moving the call to the top of the module it is for clears it.
"""

E_DEFER_TOKEN_CACHE_LOCMEM: Final = CheckCode("next.defer.E003")
"""The token storage keeps claims in a `LocMemCache`.

`DEFER['TOKENS']['OPTIONS']['STORAGE']` keeps claims in a cache, `CacheStorage` or
`SpillStorage`, and its `CACHE_ALIAS` names a `LocMemCache`. A locmem cache lives inside
one process, so with several workers or hosts a redeem misses the entry another process
wrote and the client reloads the page. It runs under `manage.py check --deploy` only,
since the check cannot count the processes, so a single-process deployment silences it.
"""

E_DEFER_CALL_PASSES_NON_PROPS: Final = CheckCode("next.defer.E004")
"""A call of a client-trip component passes more than its declared props.

A client-trip component is one delivered in the `load`, `visible`, or `manual` mode by
its call site or its `component.defer()`. The call passes a prop its `component.py` does
not declare, or gives the component children or slots. The browser loads such a
component on a later request, where it renders from its declared props alone, so
anything else the call carries is lost. The tag raises `TemplateSyntaxError` with the
same reason when it renders the call, in every environment. Declaring the prop with
`component.defer(mode, props=(...))`, or moving the children into it, clears it.
"""

E_DEFER_ACCESS_OBJECT_NOT_PROP: Final = CheckCode("next.defer.E005")
"""A client-trip component declares an access rule whose `obj=` fits no declared prop.

The `obj=` names no declared prop, or names a model a URL would carry. The shell checks
the rule before it mints the call's token, with nothing but the call's props to check it
on. Naming a declared prop in `component.permission_required(perm, obj=...)` clears it.
"""

E_DEFER_BINDING_NEEDS_SESSIONS: Final = CheckCode("next.defer.E006")
"""The token `BINDING` reads the session but `django.contrib.sessions` is not installed.

`DEFER['TOKENS']['OPTIONS']['BINDING']` names such a binding, so no bound token can be
minted. It sets `needs_sessions`, as the `"session"` binding and every realtime
`TicketBinding` do. A component `tokens={"binding": "session"}` override is refused the
same way, as `ImproperlyConfigured`, when its settings are first built.
"""

E_DEFER_SEAL_LIBRARY_MISSING: Final = CheckCode("next.defer.E007")
"""The token `SEAL` names a seal whose `available()` is false.

`DEFER['TOKENS']['OPTIONS']['SEAL']` names one, as `EncryptedSeal` while the
`cryptography` package does not import. The seal refuses to build, so no client-trip
boundary can be minted in the project. Installing the package the seal needs, the
`next-dj[crypto]` extra for `EncryptedSeal`, clears it.
"""

E_DEFER_SECRET_KEY_TOO_SHORT: Final = CheckCode("next.defer.E008")
"""A signing secret is shorter than 32 characters while a component can mint a token.

The secret is `SECRET_KEY` or an entry of `SECRET_KEY_FALLBACKS`, which sign and verify
boundary tokens. A component can mint one when it declares a client-trip mode or props,
or when a template calls it with a client-trip mode, and a project that mints none is
not reported. Anyone could forge a token signed with a short secret, and a declaration
only a lazy component backend loads at render time escapes the check. Generating each
secret with `secrets.token_urlsafe(32)` clears it.
"""

E_DEFER_TOKEN_MAX_AGE_INVALID: Final = CheckCode("next.defer.E009")
"""The token `MAX_AGE` is below `1` or neither an integer nor a dotted path.

The option is `DEFER['TOKENS']['OPTIONS']['MAX_AGE']` of the shipped token backend. A
token without a lifetime is born expired, so the first read of `DEFER` raises
`ImproperlyConfigured`. An integer from `1` or the dotted path of a callable clears it.
"""

E_DEFER_TOKEN_CACHE_SHARES_SESSIONS: Final = CheckCode("next.defer.E010")
"""The token cache stores where the session cache does.

`DEFER['TOKENS']['OPTIONS']['CACHE_ALIAS']` of a `CacheStorage` or `SpillStorage` stores
where `SESSION_CACHE_ALIAS` does while `SESSION_ENGINE` is the cache or the cached
database engine. Two aliases store in one place when they name the same alias, or the
same backend class and the same `LOCATION`. Tokens and sessions then share one cache,
where each evicts the other. Giving tokens a cache alias of their own clears it.
"""

E_DEFER_PROP_TOKEN_UNMINTABLE: Final = CheckCode("next.defer.E011")
"""A declared prop of a component carries a type or a constant no token holds.

The prop is declared through `component.defer(props=...)` or `component.props()`. It is
annotated, in a `@component.context` parameter of the same name, with a type no boundary
token carries, or a call site passes it a constant the token refuses, such as `"2"` for
an `int` prop. Every render of that call would raise `BoundaryPropsError` when it mints
the token, so the check reports it before the first one. An unannotated prop takes any
`str`, `int`, `float`, `bool`, `None` or list of those, so only an annotated prop or an
out-of-range constant ever reaches the check.
"""

E_DEFER_TOKEN_CACHE_MISSING: Final = CheckCode("next.defer.E012")
"""The cache of the token storage is no entry of `CACHES`.

`DEFER['TOKENS']['OPTIONS']['CACHE_ALIAS']` of a `CacheStorage` or `SpillStorage` names
an alias `CACHES` does not configure. A page that stores a boundary token there raises
`InvalidCacheBackendError`, which is every page with a client-trip boundary under
`CacheStorage` and one whose token outgrows `MAX_BYTES` under `SpillStorage`.
"""

W_DEFER_GZIP_BUFFERS_STREAM: Final = CheckCode("next.defer.W001")
"""`GZipMiddleware` is listed below Django 6.1 while next.dj encodes no page stream.

`django.middleware.gzip.GZipMiddleware` is in `settings.MIDDLEWARE` and
`DEFER['DELIVERY']['OPTIONS']['STREAM']` is not `False`. next.dj encodes no page stream
while `NEXT_FRAMEWORK['COMPRESSION']['ENABLED']` is off, while `CONTENT_TYPES` matches
no `text/html`, or while `STREAMS` is `"middleware"` and
`next.middleware.CompressionMiddleware` is not listed. That middleware compresses a
stream without flushing below Django 6.1, so every page a gzip client asks for is
assembled inline rather than streamed. Upgrading to Django 6.1, or replacing the
middleware with `next.middleware.CompressionMiddleware` and turning
`COMPRESSION['ENABLED']` on, clears it.
"""

W_DEFER_CONNECTION_STATE_MISSING: Final = CheckCode("next.defer.W002")
"""Per-connection state has no `ConnectionState` backend whose `covers` names it.

The state is a tenant router or a `SET` issued by a middleware the framework detects. A
pool thread opens its own connection without that state, so every deferred job of every
response runs on the request thread instead. Listing a `ConnectionState` backend that
covers the source in `NEXT_FRAMEWORK['DEFER']['CONNECTION_STATE']`, or setting
`next_stateless = True` on a router that keeps no state, clears it.
"""

W_DEFER_RELOAD_READS_UNDECLARED: Final = CheckCode("next.defer.W003")
"""A component that declares props reads a name a reload never gives it.

Its template reads a top-level variable that is neither a declared prop, a key of one of
its `@component.context` callables, a name a context processor gives, nor a loop or
`{% with %}` local, or its `error.djx` reads one that is neither a declared prop,
`error`, nor a name a context processor gives. It also covers a parameter of its
`@component.context` callables without a default that only a context key of its name
fills, and that no declared prop, context key, context processor, or kwarg a page route
captures gives. A reload or a retry renders such a component from its declared props
alone, so the variable reads empty and the parameter resolves without the call site. A
component with a keyless context callable is skipped, since its keys are unknown, and so
is every component while a context processor refuses a bare request. Declaring the name
as a prop, computing it in a keyed callable, or defaulting the parameter clears it.
"""

W_DEFER_UNGUARDED_RELOAD: Final = CheckCode("next.defer.W004")
"""A client-trip component call sits under a template condition with no access rule.

The call sits under `{% if %}`, a `{% for %}` whose sequence reads `user`, `request`, or
`perms` or a name a `{% with %}` or a loop binds from them, a `{% has_perm %}` that
names an object or a variable permission or holds the call in its `{% else %}` branch,
or a component that declares an access rule, in a page or a component template. The
called component declares no access rule of its own. The reload request of the component
runs the page refusal, the page guards, the literal model permissions of the
`{% has_perm %}` tags around the call and the component's own rule, so a template
condition the page shows it under is not held on that request, and a visitor who loses
that access keeps loading the component until the token expires after `MAX_AGE`.
Declaring the access the page implies with `component.login_required()` or
`component.permission_required()`, or moving the check into a page
`@context(..., guard=True)` callable and out of the template, clears it.
"""

W_DEFER_STREAM_CSP_REFUSES_SCRIPTS: Final = CheckCode("next.defer.W005")
"""Streaming is on and a CSP policy blocks the inline scripts of a streamed page.

A CSP middleware is listed, while `NEXT_FRAMEWORK['CSP_NONCE']` is off or the enforced
`SECURE_CSP` of Django's own middleware restricts script elements through
`script-src-elem`, `script-src` or `default-src` without `CSP.NONCE` and without an
`'unsafe-inline'` browsers honour. A streamed page writes each deferred boundary as an
inline script, so the browser refuses those scripts and every boundary keeps its loading
UI. The policy of django-csp is not read, so with that middleware only `CSP_NONCE` is
checked. Keeping `CSP_NONCE` on with the nonce in the script sources, or setting
`DEFER['DELIVERY']['OPTIONS']['STREAM']` to `False`, clears it.
"""

W_DEFER_POOL_BELOW_CONCURRENCY: Final = CheckCode("next.defer.W006")
"""A PostgreSQL pool holds fewer connections than a process may use at once.

The alias sets `OPTIONS['pool']` and the pool holds fewer connections than
`DEFER['REQUEST_CONCURRENCY']` plus `DEFER['EXECUTOR']['OPTIONS']['MAX_WORKERS']`, the
connections one process may hold at once. `REQUEST_CONCURRENCY` counts the requests a
process serves at once, the threads of a WSGI worker or the concurrency limit of an ASGI
one. The size is `max_size`, else `min_size`, and `pool=True` reads the psycopg_pool
default of four, all from the settings without importing psycopg. A deferred job then
waits for a connection another thread holds. Raising `max_size` to the connection
budget, or lowering `MAX_WORKERS`, clears it.
"""

W_DEFER_MAX_AGE_BELOW_SHELL_CACHE: Final = CheckCode("next.defer.W007")
"""The static token `MAX_AGE` is below the lifetime of a page a shared cache may store.

The `MAX_AGE` is that of the shipped token backend and the page has a static `cache`. A
CDN then hands out a shell whose boundary tokens already expired, so every client-trip
boundary reloads the page. A page with a callable `cache` and a callable `MAX_AGE` are
not read, and the check cannot tell which pages hold a client-trip boundary.
"""

W_DEFER_THREAD_STATE_MISSING: Final = CheckCode("next.defer.W008")
"""Thread-local scoping has no `ThreadState` backend whose `covers` names it.

The scoping is a library or a middleware listed in `EXECUTOR['THREAD_LOCAL_MIDDLEWARE']`
that keeps request state on the thread. A pool thread does not inherit that state, so
every deferred job of every response runs on the request thread instead. Listing a
`ThreadState` backend that covers the source in
`NEXT_FRAMEWORK['DEFER']['THREAD_STATE']` clears it.
"""

W_DEFER_POOL_TIMEOUT_PAST_DEADLINE: Final = CheckCode("next.defer.W009")
"""A PostgreSQL pool `timeout` exceeds `DEFER['DEADLINE']`.

The alias sets `OPTIONS['pool']` with an acquisition `timeout` above the deadline,
`pool=True` reading the psycopg_pool default of thirty seconds. A deferred job blocked
on the pool holds its thread after its boundary settled as a timeout. Setting the pool
`timeout` at or below the deadline clears it.
"""

W_DEFER_DURABLE_WITH_CONNECTION_STATE: Final = CheckCode("next.defer.W010")
"""A deferred job runs code with `durable=True` while a `ConnectionState` is listed.

`DEFER['CONNECTION_STATE']` lists a backend, and a module a deferred job runs code from
passes `durable=True`. The module is the `component.py` of a component that defers, the
`page.py` of a page with a `loading.djx` in its chain, or the file of one of that page's
deferred `@context` callables. A `ConnectionState` replays its state with
transaction-local statements, so a job runs inside a transaction and a durable atomic
block there raises. The scan reads the literal keyword in the source, skips a file it
cannot read or parse, and does not follow helpers or dependency providers. Dropping
`durable=True` from code a deferred boundary runs, or rendering it inline, clears it.
"""

W_DEFER_TOKEN_MAX_AGE_OVER_DAY: Final = CheckCode("next.defer.W011")
"""The token `MAX_AGE` of the shipped backend is above one day.

The option is `DEFER['TOKENS']['OPTIONS']['MAX_AGE']` and one day is `86400` seconds. A
leaked reload token stays usable that long, so a `MAX_AGE` of a day or less clears it.
"""

W_DEFER_TOKEN_CACHE_UNPICKLE_RISK: Final = CheckCode("next.defer.W012")
"""A cache token storage leaves `CACHE_ALIAS` unset, so claims use the `default` cache.

`DEFER['TOKENS']['OPTIONS']['STORAGE']` names `CacheStorage` or `SpillStorage`. Django
unpickles a cache entry before the token's MAC is checked, so whoever can write that
cache can run code in every process. Setting `CACHE_ALIAS` to a cache whose writers are
trusted exactly like those of the session cache clears it.
"""

W_DEFER_BUNDLE_RUNTIME_DISABLED: Final = CheckCode("next.defer.W013")
"""`NEXT_JS_OPTIONS['policy']` is `disabled` while a page needs a runtime bundle.

The bundle registers with the runtime, as when a zone reloads to its loading UI, a
`{% more %}` sets `prune=` or `url=`, or a component loads on a later request or
declares props. No page loads the runtime, so no bundle tag renders and that markup
stays inert. Setting the policy to `auto`, or to `manual` with a tag of your own that
loads the runtime above `{% collect_scripts %}`, clears it.
"""

W_DEFER_BINDING_BINDS_NOBODY: Final = CheckCode("next.defer.W014")
"""The token `BINDING` binds nothing while authentication runs and tokens are minted.

`DEFER["TOKENS"]["OPTIONS"]["BINDING"]` names a binding whose `binds` is false, such as
`"none"`, while `AuthenticationMiddleware` runs and a component mints boundary tokens,
so a token minted for one signed-in user opens the boundary for any client that obtains
it until it expires. Dropping `BINDING` for the default `"auto"`, or setting it to
`"user"` or `"session"`, clears it, and a project whose client-trip boundaries show only
public content silences it through `SILENCED_SYSTEM_CHECKS`.
"""

W_DEFER_PARALLEL_WITHOUT_POOL: Final = CheckCode("next.defer.W015")
"""A PostgreSQL alias has no `OPTIONS['pool']` while `EXECUTOR['PARALLEL']` is on.

A deployment check, run only by `manage.py check --deploy`. The message gives the
connections one process may hold on the alias, `DEFER['REQUEST_CONCURRENCY']` plus
`DEFER['EXECUTOR']['OPTIONS']['MAX_WORKERS']`. Pool threads start on demand, so these
connections open at the peak of load, and the sum over every worker process of every
host has to fit `max_connections`. With `CONN_MAX_AGE` at `0` each boundary a pool
thread runs also opens a new connection. A pooler in transaction mode, `OPTIONS['pool']`
or a lower `MAX_WORKERS` answers it, and `SILENCED_SYSTEM_CHECKS` records that it fits.
"""

W_DEFER_IDLE_PAGE_DEFER: Final = CheckCode("next.defer.W016")
"""A `page.py` calls `page.defer()` while no `loading.djx` defers the page.

No `loading.djx` in the directory of the page or a directory above it defers the page.
The call tunes the job of a page boundary only, so it changes nothing there. Adding a
`loading.djx` or removing the call clears it.
"""

W_DEFER_SNAPSHOT_WITHOUT_TRIP: Final = CheckCode("next.defer.W017")
"""A component declares `snapshot=False` while nothing loads it on a later request.

No call site in a page or a component template resolves to `load`, `visible` or `manual`
for it, or, with no call site, its `component.defer()` names none of them. Such a
boundary holds no token to fetch with, so a restored snapshot keeps it as it was and the
option changes nothing. A client-trip mode or removing `snapshot=False` clears it. A
call on a page outside the protocol counts as none, since the page renders it in place.
"""

W_DEFER_PAGE_OUTSIDE_PROTOCOL: Final = CheckCode("next.defer.W018")
"""A `page.py` calls `page.defer()` while its page is outside the protocol.

`page.protocol(enabled=False)` of the page or of the nearest `page.py` above it that
calls `page.protocol()` applies. Such a page renders its page boundary in place and
queues no job, so the call changes nothing. Removing the call clears it, and so does
`page.protocol(enabled=True)`. `next.defer.W016` skips the page.
"""

W_DEFER_TOKEN_CACHE_DUMMY: Final = CheckCode("next.defer.W019")
"""The cache of the token storage is a `DummyCache`, which keeps nothing.

`DEFER['TOKENS']['OPTIONS']['CACHE_ALIAS']` of a `CacheStorage` or `SpillStorage` names
it. The page renders, and the reload of every boundary whose token lies in the cache is
refused, so the client reloads the page instead.
"""

__all__ = [
    "E_BOUNDARY_OUTSIDE_MODULE",
    "E_DEFER_ACCESS_OBJECT_NOT_PROP",
    "E_DEFER_BINDING_NEEDS_SESSIONS",
    "E_DEFER_CALL_PASSES_NON_PROPS",
    "E_DEFER_PROP_TOKEN_UNMINTABLE",
    "E_DEFER_SEAL_LIBRARY_MISSING",
    "E_DEFER_SEAL_PROTECTS_NOTHING",
    "E_DEFER_SECRET_KEY_TOO_SHORT",
    "E_DEFER_TOKEN_CACHE_LOCMEM",
    "E_DEFER_TOKEN_CACHE_MISSING",
    "E_DEFER_TOKEN_CACHE_SHARES_SESSIONS",
    "E_DEFER_TOKEN_MAX_AGE_INVALID",
    "W_DEFER_BINDING_BINDS_NOBODY",
    "W_DEFER_BUNDLE_RUNTIME_DISABLED",
    "W_DEFER_CONNECTION_STATE_MISSING",
    "W_DEFER_DURABLE_WITH_CONNECTION_STATE",
    "W_DEFER_GZIP_BUFFERS_STREAM",
    "W_DEFER_IDLE_PAGE_DEFER",
    "W_DEFER_MAX_AGE_BELOW_SHELL_CACHE",
    "W_DEFER_PAGE_OUTSIDE_PROTOCOL",
    "W_DEFER_PARALLEL_WITHOUT_POOL",
    "W_DEFER_POOL_BELOW_CONCURRENCY",
    "W_DEFER_POOL_TIMEOUT_PAST_DEADLINE",
    "W_DEFER_RELOAD_READS_UNDECLARED",
    "W_DEFER_SNAPSHOT_WITHOUT_TRIP",
    "W_DEFER_STREAM_CSP_REFUSES_SCRIPTS",
    "W_DEFER_THREAD_STATE_MISSING",
    "W_DEFER_TOKEN_CACHE_DUMMY",
    "W_DEFER_TOKEN_CACHE_UNPICKLE_RISK",
    "W_DEFER_TOKEN_MAX_AGE_OVER_DAY",
    "W_DEFER_UNGUARDED_RELOAD",
]
