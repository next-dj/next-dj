.. _internals-overview:

Internals overview
==================

next.dj is built from the subsystems mapped below, which share one settings layer, one dependency resolver, and one signal bus.
This page maps them and shows how signals flow between them.

.. note::

   If you want to know how to extend the framework rather than how it works inside, read :doc:`/content/topics/extending` first.
   That page covers the extension mechanisms and the decision tree for choosing between them.
   The pages here explain the implementation.

.. contents::
   :local:
   :depth: 2

Subsystems
----------

.. list-table::
   :header-rows: 1
   :widths: 25 50 25

   * - Subsystem
     - Responsibility
     - Public module
   * - Pages
     - Page modules, layouts, body sources, context, processors.
     - ``next.pages``
   * - Bridge
     - The async runtime that runs coroutines to their result from sync code, and restores the context of deferred work.
     - ``next.bridge``
   * - Components
     - Component discovery, loading, rendering, slots, context.
     - ``next.components``
   * - URLs
     - File router, dispatcher, reverse helpers, hot reload.
     - ``next.urls``
   * - Views
     - The page views the URL router mounts and the per-request route decision.
     - ``next.views``
   * - Forms
     - Form action registry, dispatch, validation, formsets.
     - ``next.forms``
   * - Assets
     - Asset discovery, collector, kinds, backends, JS context.
     - ``next.assets``
   * - Partial
     - Zones, patches, SSE streams, partial protocol backend.
     - ``next.partial``
   * - Router
     - The server side of the client router, shared layouts kept across navigations, active links, speculation rules.
     - ``next.router``
   * - Defer
     - Deferred boundaries, their tokens and job lanes, and async page code driven from sync views.
     - ``next.defer``
   * - Boundaries
     - The boundary unit every area shares and the inline error boundary that contains a failed subtree behind its error UI.
     - ``next.boundaries``
   * - Transactions
     - The transaction policy of the framework views and the lazy savepoints around rendered subtrees.
     - ``next.transactions``
   * - Compression
     - Response compression with zstd, brotli, and gzip, negotiated per request.
     - ``next.compression``
   * - Realtime
     - Topics, brokers, topic streams, the WebSocket app, tickets and bindings, presence, upstream handlers, the form tunnel.
     - ``next.realtime``
   * - Scripts
     - Third-party scripts, their discovery, and head injection.
     - ``next.scripts``
   * - Consent
     - Visitor consent backend and categories.
     - ``next.consent``
   * - Site
     - Site origin and indexability.
     - ``next.site``
   * - SEO
     - Sitemap and robots discovery, the items registry, the sitemap and robots views.
     - ``next.seo``
   * - Dependencies
     - Parameter resolver, providers, request cache.
     - ``next.deps``
   * - Permissions
     - Object permission predicates, the access rules a page or component declares, the ``has_perm`` template tag.
     - ``next.permissions``
   * - Server
     - Autoreload watcher, watch specs, the development ASGI server, its checks, signals.
     - ``next.server``
   * - Config
     - Settings access, defaults, helpers.
     - ``next.conf``
   * - Testing
     - Test client, signal recorder, isolation.
     - ``next.testing``
   * - App
     - Django ``AppConfig`` that applies every area manifest during ``ready()``, its receivers, port slots, and startup steps, then runs app module autodiscovery of ``deps``, ``permissions``, ``forms``, ``realtime``, and ``signals`` and the component bootstrap.
     - ``next.apps``

Bootstrap
---------

Django calls ``NextFrameworkConfig.ready()`` once per process after all applications load.
Every area declares what it wires at startup in a ``Manifest`` of its ``manifest`` module, and ``next.apps.areas`` lists the manifests in one explicit order that matters.
A signal reaches the receivers of an earlier area first, and the lifecycle participants of the page view open their blocks in that order.
The framework system checks are registered by then, since ``next.apps.areas`` imports every area's manifest and each manifest names its checks module and its codes module.

``ready()`` runs the passes over the manifests listed below and then the installers.

1. The receiver pass connects every signal receiver of every manifest, the ordered tables for ``setting_changed`` and ``settings_reloaded`` and the explicit ``connects`` pairs, each with a ``dispatch_uid`` of its module and qualified name, so no module connects a receiver at import time.
2. The composition pass walks the manifests again and for each one binds its ``next.ports`` slots, runs its startup steps, registers its page declarations, its lifecycle participants, its page script providers, its page passes, and its node reads.
   The dependency resolver setting applies in the startup step of ``deps``, ahead of every area that imports user modules.
3. The installers come last, the development server's reloader having been connected in the receiver pass through ``autoreload_started`` of the ``server`` manifest.
   ``autodiscover.install()`` imports the ``deps``, ``permissions``, ``forms``, ``realtime``, and ``signals`` modules of every installed application outside Django and next.dj, in that order, so providers, object permissions, shared forms, upstream handlers, and receivers register before the first request arrives.
   The last, ``components.install()``, bootstraps the components into the Django runtime, after the providers a ``component.py`` may need are in place.

Adding a feature touches its own manifest and one line of ``next.apps.areas``, and no central table.
See :doc:`/content/ref/apps` for the canonical ordering and the full API, and :doc:`adding-an-area` for the contract of a new area.

The boot pays for registration and wiring.
Unless ``LAZY_COMPONENT_MODULES`` is on, it also walks the page trees and runs every routed ``page.py`` and every discovered ``component.py``, so every form action is declared before the first request.
Nothing compiles a template at this point.

The first request pays for what the boot left lazy.
The router builds its patterns from the page tree on the first resolve, the resolver instantiates its providers on the first callable it fills, and a page module enters the mtime-keyed memo the first time something loads it.

A warm request pays neither of those.
It reads the structures the boot and the first request left behind and compares the versions that guard them, and :doc:`request-lifecycle` is the canonical account of what survives a response and what every request still computes.

.. _internals-process-state:

Process state
-------------

Every memo of the framework is built on a primitive of ``next.caches`` and names the sources its value follows, so a move of one source drops every value that follows it in one step.
A forked child starts with fresh state, because ``FORK`` moves in the child and every lock that outlives a request is renewed there.
A request of the parent stays with the parent, so its locks are never listed for renewal and serving requests does not grow that list.
The rejected alternative is a ``setting_changed`` receiver written beside each cache, which a new cache can forget and no test can see missing, while a primitive without ``depends=`` fails the state test below.

``SETTINGS`` moves on any Django setting change and on every framework settings reload, ``FRAMEWORK`` on a framework reload only, ``ROUTES`` when the page routers reload, and ``FORK`` in a forked child.
A move runs every reset attached to the source in the order each attached and then advances ``Source.version``, and a memo that compares on read, like a page plan, reads that version instead of attaching a reset.
A reset that raises is logged and stops no other reset, and the move raises an ``ExceptionGroup`` of every failure once all of them ran.

.. list-table::
   :header-rows: 1
   :widths: 25 45 30

   * - Primitive
     - What it holds
     - When it drops
   * - ``BoundedCache``
     - Entries up to a bound, the oldest inserted evicted first.
     - A source in ``depends=`` moves.
   * - ``PageCache``
     - A ``BoundedCache`` keyed by page, whose bound follows the routed page count.
     - A source in ``depends=`` moves.
   * - ``LruCache``
     - Entries up to a bound, the least recently read evicted first.
     - A source in ``depends=`` moves.
   * - ``WeakCache``
     - One entry per key object, kept while that object lives.
     - The key object is collected, or a source in ``depends=`` moves.
   * - ``Memo``
     - One value built on first read, and a build a move overtakes keeps nothing.
     - A source in ``depends=`` moves.
   * - ``KeyedMemo``
     - One value while every read asks with a key equal to the one it was built for, such as a registry version, and a build that answers ``Unkept(value)`` serves its caller and keeps nothing.
     - The key changes, or a source in ``depends=`` moves.
   * - ``Lazy``
     - The value its build makes on first read or the one ``put`` places, which is how ``current_resolver()`` answers the resolver in force after a swap.
     - A source in ``depends=`` moves, or ``forget()`` runs.
   * - ``PerThread``
     - One value per thread, built on the first read on that thread.
     - A source in ``depends=`` moves, for every thread at once.
   * - ``IdentityMemo``
     - One value while the key it was built from is the same object.
     - The key object changes, or ``forget()`` runs.
   * - ``memo(*sources)``
     - The ``functools`` cache of a function, returned as a ``Memoised``.
     - A listed source moves.
   * - ``pure_cache``
     - The ``functools`` cache of a function whose result follows only from its arguments and the code.
     - Never, since nothing it reads can change.
   * - ``Registry``
     - Ordered entries, with a ``version`` drawn from ``SERIALS`` on every change so no two changes share one.
     - ``reset`` puts back the initial entries when a source in ``depends=`` moves.
   * - ``lock()``, ``rlock()``
     - A ``ForkLock`` or ``ForkRLock``, the lock of an object that outlives a request.
     - A forked child finds it free.
   * - ``brief_lock()``, ``brief_rlock()``
     - A plain lock of ``threading`` for an object that ends with one request, stream or call.
     - With its owner, and a fork neither lists nor renews it.
   * - ``KeyedLocks``
     - One re-entrant lock per key, kept while a thread holds or waits on it.
     - A forked child starts with none.

A cache whose entries carry the mtime stamp they were read under declares ``depends=()``, since the stamp revalidates each entry on read.

``tests/test_state.py`` scans ``next/`` with ``ast`` and fails on a bare ``functools`` cache, a cache or memo without ``depends=``, a module-level container or private holder the module writes without a reset attached to a source, a rebound global, a bare ``vars()`` view, a module-level ``itertools.count``, a raw lock of ``threading`` and a module-level ``brief_lock()``, naming the file, the line and the primitive to use.
Its list of known exceptions only shrinks.
``tests/test_locks.py`` serves deferred pages and fails when a request adds a lock to the ones a fork renews.
The leak guard of the test suite names a test that leaves a framework receiver of ``setting_changed``, ``settings_reloaded`` or ``routes_reloaded`` disconnected, since every later memo would then outlive a settings change.
``tests/test_threads.py`` scans ``next/`` the same way and fails on a call that runs on the default executor of a loop, ``asyncio.to_thread`` included, since the framework runs blocking work only on threads it owns, see :doc:`/content/ref/bridge`.
It also fails on a module that starts a thread its table does not list with how that thread treats database connections, and on a listed module that no longer starts one.

.. _internals-failure-log:

Contained failures
------------------

``FailureLog`` of ``next.diagnostics`` applies the policy :ref:`topics-failure-containment` states, and every area that runs project code holds one.
``guard(key, message, *args, catch=(Exception,), pass_through=INTENDED_EXCEPTIONS, detail=None)`` answers a ``Guard``, the context manager that contains the exception its block raises.
After the block, ``failed`` tells whether it contained one, and ``error`` holds the exception for a caller that memoises the failure.
``catch`` narrows the contained exceptions to ``Exception`` subclasses, so ``KeyboardInterrupt`` and ``SystemExit`` always propagate, and a call site outside any view passes ``pass_through=()``.
``detail`` draws message arguments from the exception while the key stays the one the caller passed.

``warn(key, message, *args)`` logs a failure that carries no traceback at the same rate.
``emit(level, key, message, args, exc_info=None)`` is the rate-limited write both reach, keyed as given rather than wrapped in a tuple.
``FRAMEWORK`` resets every log, so a settings reload makes each failure log again.

How they compose
----------------

A request passes from ``next.urls`` through ``next.pages`` and ``next.deps`` to ``next.assets`` and ``next.components`` before the final HTML returns to the client.
Form submissions take a parallel path through ``next.forms``, which on validation failure reuses the same render pipeline.
Partial requests take a zone-patch path through ``next.partial``, which renders the targeted zones through the same render pipeline and returns patches instead of a full page.
:doc:`request-lifecycle` traces the render and form paths end to end.
:doc:`boundary-pipeline` traces deferred boundaries and their streams, :doc:`router-pipeline` the client router navigation, and :doc:`client-runtime` the browser runtime they run in.
:doc:`partial-pipeline` traces the zone-patch path, and :doc:`/content/topics/partial-rendering/how-it-works` states it the way a user meets it.

Signals fan out
---------------

Most cross subsystem coordination happens through signals.
Every area sends signals of the kinds the diagram groups, and only a few of them coordinate the framework itself.

.. mermaid::

   flowchart LR
       Areas["Every area"]
       URLs["next.urls"]
       Conf["next.conf"]
       Server["next.server"]
       Audit["Audit and metrics"]
       Tests["Backend tests and diagnostics"]
       Cache["Cache invalidation"]
       Watch["Long lived listeners"]

       Areas -- "registration signals" --> Watch
       Areas -- "render, dispatch, and stream events" --> Audit
       Areas -- "backend loaded signals" --> Tests
       URLs -- "routes_reloaded" --> Cache
       Conf -- "settings_reloaded" --> Cache
       Conf -- "settings_reloaded" --> Areas
       Server -- "watch_specs_ready" --> Watch

The named edges are the coordinating signals.
``settings_reloaded`` lets an area reapply its settings, as the dependency resolver and the router do, while ``routes_reloaded`` tells a cache keyed by URL that the route tree changed, and ``watch_specs_ready`` announces the resolved autoreload spec set.
:doc:`/content/topics/signals` explains how receivers use them, and :doc:`/content/ref/signals` is the canonical catalog of signal names, senders, and payloads.
``next.transactions`` sends no signal of its own.

.. _internals-subsystem-dependencies:

Subsystem dependencies
----------------------

The areas of ``next/`` stack in layers, and an area imports at runtime only from its own layer or the layers below it.
``tests/test_layers.py`` reads the import graph of the package with ``ast`` and holds the layers and the contracts below.
Its list of known exceptions is empty, so a new import that breaks a contract fails the test, and the fix moves the shared code down a layer or opens a slot of ``next.ports``.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Layer
     - Areas
   * - foundation
     - The flat cross-area modules (``next.backends``, ``next.caches``, ``next.connections``, ``next.diagnostics``, ``next.discovery``, ``next.djx``, ``next.errors``, ``next.grammar``, ``next.html``, ``next.identity``, ``next.intercept``, ``next.interpolation``, ``next.introspect``, ``next.lifecycle``, ``next.manifest``, ``next.marks``, ``next.paths``, ``next.ports``, ``next.reads``, ``next.requests``, ``next.seeding``, ``next.serializers``, ``next.stamps``, ``next.streams``, ``next.urlconfs``, ``next.utils``, ``next.wire``), plus ``next.conf``, ``next.site``, and the check tags of ``next.checks``.
   * - kernel
     - ``next.bridge``, ``next.permissions``, ``next.csrf``, ``next.transactions``, and ``next.compression`` at the bottom, then ``next.deps``, ``next.boundaries``, ``next.components``, ``next.pages``, ``next.assets``, ``next.forms``, and ``next.urls`` in that order.
   * - protocol
     - ``next.partial``, the transport the router, realtime, and defer features stand on.
   * - features
     - ``next.defer``, ``next.router``, ``next.realtime``, ``next.seo``, ``next.scripts``, and ``next.consent``.
   * - composition
     - ``next.views``, ``next.templates``, ``next.templatetags``, ``next.middleware``, ``next.server``, ``next.management``, ``next.signals``, ``next.apps``, and the lazy façade of ``next`` itself.
   * - testing
     - ``next.testing``, which may import every other layer.

The test enforces these contracts.

- A lower layer never imports a higher one at runtime.
  An import under ``TYPE_CHECKING`` may point upward, which is how a signature names a type of a higher area without a cycle.
- Inside the kernel each area imports only the areas listed before it, so the kernel has no import cycle.
- A kernel area never imports a protocol or feature area, at runtime or under ``TYPE_CHECKING``.
  A feature reaches down into the kernel through the boundary unit of ``next.boundaries``, a context key, or a slot of ``next.ports`` that ``AppConfig.ready()`` binds, and each slot keeps a fallback for a site that runs without the feature.
- Features stay independent of each other.
  ``next.scripts`` depends on ``next.consent`` by design, and the test names that pair explicitly.
- A ``checks`` module may inspect its neighbours more widely than the rest of its area, so the layer contracts skip it.
  It may import any other ``checks`` module and any code up to the feature layer, and never composition or testing code unless its own area sits there.
- Every import statement runs at module level, so the graph the test reads is the graph the interpreter builds.

``next.permissions`` imports no model and keeps off Django's ``BaseBackend``, whose module imports the auth models, so ``AUTHENTICATION_BACKENDS`` can name its backend before the app registry is ready.
``tests/test_imports.py`` covers the other half of the import story, importing every module first in a fresh interpreter, so the order Django loads apps in never breaks a partially initialised package.

Module map
----------

Each subsystem keeps a shallow module layout, and a submodule becomes a package of its own only when one concern splits across several bodies.
Most areas follow the recurring names :doc:`adding-an-area` describes, ``manager``, ``registry``, ``backends``, ``manifest``, ``checks``, and ``signals`` among them, and the source tree under ``next/`` is the full map.
The areas below are the ones whose layout the names alone do not explain.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Subsystem
     - What its layout holds
   * - ``next.bridge``
     - The async runtime of the kernel, which runs ``async def`` code to its result from a sync caller, serves its thread-sensitive calls on the calling thread, and restores the context snapshots of deferred work, see :doc:`/content/ref/bridge`.
       ``hops`` is the only module that reads or writes the private surface of asgiref, so an asgiref release that moves that surface fails in one place, and the contract tests in ``tests/bridge/test_hops.py`` pin the releases the runtime is known to work on.
   * - ``next.defer``
     - Deferred boundaries from the queued job to the settled wrapper, split into packages by stage.
       ``assembly`` decides whether a render delivers its jobs inline or streams them after the shell, ``coordinator`` schedules the jobs of one response, ``executors`` holds the pool the jobs run on, ``connections`` keeps a job on a pool thread safe for Django connections, ``response`` writes the wrapper markup and the streams that settle it, and ``tokens`` signs the capability a browser presents to load a client-trip boundary later.
   * - ``next.partial``
     - The zone-patch protocol, with the patch verbs and the zones of a compiled template in the ``registry`` package and the shaping of form action outcomes into patch envelopes in the ``shaping`` package.
       :doc:`partial-pipeline` walks what each module does on a zone request.
   * - ``next.pages``
     - The ``manager`` package holds the ``Page`` manager and its singleton, ``graph`` the dependency graph the context callables of an async render run along, and ``metadata`` the fold of settings defaults and ``page.py`` declarations into the resolved head.
   * - ``next.forms``
     - ``dispatch`` splits the POST pipeline into ``effects``, ``permissions``, ``responses``, and ``wizard`` behind the ``FormActionDispatch`` façade, and ``build`` holds the form construction that rendering and dispatch share.

The flat cross-area modules at the root of ``next/`` are listed under `Subsystem dependencies`_, and :doc:`/content/ref/index` documents the public ones.

.. _internals-request-namespace:

The request namespace
---------------------

Every area keeps its per-request state in one object, ``request.next``, a ``RequestNext`` of ``next.requests``, in place of attributes set by name on the request.
Each slot has one owning area, and a contract test scans the sources so no area reads or writes a slot it does not own.
``next_of`` returns the namespace and creates it on the first call, ``held_next`` returns ``None`` while none exists, and both raise :exc:`~django.core.exceptions.ImproperlyConfigured` for a foreign value under the attribute.
``mark_purpose`` records the ``Purpose`` and the ``PrefetchDepth`` of a request in its ``RequestInfo``.
The public contract is in :ref:`ref-request-next`.

.. autoclass:: next.requests.RequestInfo

.. autoclass:: next.requests.RequestNext
   :members: purpose, depth, fork, adopt
   :no-special-members:

.. autofunction:: next.requests.next_of

.. autofunction:: next.requests.held_next

.. autofunction:: next.requests.mark_purpose

See also
--------

.. seealso::

   :doc:`request-lifecycle` for the end to end request path.
   :doc:`/content/topics/extending` for the user-facing extension mechanisms built on top of this architecture.
   :doc:`/content/topics/signals` for the signal catalog.
   :doc:`/content/ref/index` for the public API.
