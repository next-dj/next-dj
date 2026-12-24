.. _ref-ports:

Ports reference
===============

Module summary
--------------

``next.ports`` holds the seams an extension wraps to change what one subsystem hands another.
An extension reads the implementation a slot holds with ``get()`` and sets a wrapper that delegates to it with ``set()``, from the ``ready()`` of an application listed after ``next``, see :ref:`topics-extending-ports`.
A page script provider or a page pass joins its ranked list with ``register`` instead.
Each port below opens with what its implementation answers, which is what a wrapper sees and may change, and then names the import the slot keeps out of its caller.

Each port is a pair of a ``Protocol`` that states the method contract the caller depends on and a slot object that holds the one implementation composed at startup.
The caller imports the slot instead of the implementing subsystem, so the two areas stay decoupled while the call still lands on real code.
Each slot is bound in ``NextFrameworkConfig.ready()`` and never rebuilt on a settings reload, which is what separates it from the settings-driven backend managers in :doc:`backends`.

``PortSlot`` is the shared holder every port uses.
It is built with the subject its message names, and it starts unbound and raises :class:`~django.core.exceptions.ImproperlyConfigured` naming that subject when read before the app finished starting, which is the type the system checks already report as a configuration error.

The page view in ``next.views`` sits above ``next.partial`` and calls it directly, and a form backend answers through the ``ResponseShaper`` its ``OPTIONS["SHAPER"]`` entry names, a dotted path ``next.forms`` imports only when a backend first shapes a response, see :doc:`forms`.
The async runtime of ``next.bridge`` sits in the kernel below every area that runs ``async def`` code from sync code, so those areas import it and no port leads to it, see :doc:`bridge`.

``PageScan`` is the page-tree scan the checks and the discovery helpers run, a single ``load_scanned_page_modules`` that executes every routed ``page.py`` and answers the ones that loaded.
``next.pages.scan`` reads the route manager from ``next.discovery``, so discovery reaches the scan back through ``page_scan_slot`` rather than through an import that would close the loop.

``RouteAccess`` builds page backends and route managers and answers the URL pattern parser.
It answers the concrete classes of ``next.urls`` rather than an abstraction over routing, since its one job is to defer that import.
``next.urls`` routes to pages and so imports ``next.pages``, which leaves the page watcher and the system checks needing routers from the other direction.
They read ``route_access_slot`` instead, at watch time and at check time.
``url_parser`` answers the parser the file router routes bracket segments through, for a caller that has a route string and no router to ask.
``page_routes`` answers a ``PageRoute`` of ``next.urls.routes`` per address of the tree a page at a trail belongs to, with the ``url``, the ``kwargs`` a match hands the page, and the ``urlconf`` of each, and an empty tuple when the router refuses the trail.
The intercept checks compare a target with an intercept through it, address by address.
``answers_in`` tells whether a page tree over a directory has an address in a URLconf, which the form dispatch asks before it runs a page-scoped action.
``publish_intercepts`` publishes the intercepts of every page tree the live routers route, which ``next.intercept`` calls to fill its table.

``Assets`` is the asset-manager surface one page render calls, a collector, page and component asset discovery, and placeholder injection.
``next.assets`` reads page trees and page modules and so imports ``next.pages``, so the render path reads ``assets_slot`` rather than importing the asset manager back.
``collect_component_assets`` folds the co-located assets of one composite component into a caller-supplied collector, which is how a component render reaches the asset pipeline from the same side.
``runtime_loads`` answers whether a page loads the runtime script, which the error UI of every boundary reads to tell whether it can offer a retry.
Every method resolves the manager when it is called rather than when the slot is bound, so a settings reload that drops the wrapped manager still reaches every later render.

``TemplatePass`` rewrites the nodes of a framework template compiled once and held, while ``compile_nodelist`` of ``next.djx.Template`` runs, and notes what it found under its own key of the parser's ``extra_data``.
``next.djx`` sits at the foundation and the container compiler of ``next.views`` reads the router, so the dialect runs the pass bound to ``template_pass_slot`` rather than importing it, and an unbound slot runs none.

``PageViews`` builds the view a routed page answers with, or ``None`` for a page with no body.
``next.views`` composes the request on top of ``next.urls``, so the file router reads ``page_views_slot`` rather than importing the page view factory.

``SeoRoutes`` answers the SEO routes the lazy urlpatterns of ``next.urls`` append as their third pattern source.
``next.seo`` imports ``next.urls`` for the route manager and the reverse helper, so the pattern concat reads ``seo_routes_slot`` rather than importing the seo area back.
``patterns`` answers the routes whose source exists.
The port carries no version.
The concat's cache token reads the version of ``SEO_ROUTES`` in ``next.urls.manager``, the source of the spliced SEO routes that ``NextFrameworkConfig.ready()`` moves right after it binds the slot and the seo manager moves on every reset of its sources, so a resolve reads the token without a call across the port.

``PageScripts`` is one area's part in the head, the init payload and the declared bundles of every page render.
Unlike a slot it is a list, ``page_scripts``, a ``PortList`` that holds any number of providers in rank order, so the injector of ``next.assets`` names no feature and a new one joins without a change to the assets area.
Each provider has a ``name``, a ``priority`` that ranks it, the lowest first and a tie kept in registration order, and the ``keys`` of the init payload it writes, which page context may not use.
``applies`` answers whether it takes part in any render under the loaded settings, and the injector asks it once per settings load, not per request.
``share`` receives the render as a ``ScriptRender`` and answers a ``ScriptShare``, or ``None`` for nothing.
A ``ScriptRender`` names the request, the ``page.py``, the collector, whether the page loads the runtime and whether it streams, mints the nonce on demand, and resolves the URL of a declared bundle.
Its ``entries`` hold the request entries of every provider once all of them ran, which is how the router hands the scripts entries to a navigation.
The parts of a ``ScriptShare`` merge in rank order.

* ``head`` holds tags written before ``</head>``.
* ``entries`` holds payload values of this request alone, written by the default serializer whatever ``JSON_SERIALIZER`` names.
* ``shared`` holds encoded entries every request of one configuration repeats, written after ``$chunks`` and escaped once per value.
* ``before`` writes markup ahead of the init script, given the request nonce, so a bundle the init script boots finds it in the document.
* ``eager`` names declared bundles the page needs at once, their tags first and loaded ``async``.
* ``bundles`` names declared bundles the page needs, loaded as its urgency says.
* ``listed`` names the optional ``$chunks`` entries the page turns on, such as ``ws``.
* ``enclose`` wraps the output of every filled placeholder, ``stylesheet`` adds attributes to every stylesheet tag, and ``finish`` runs over the finished HTML in place of the pass the view binds.

The shipped providers rank ``release`` 100 for ``$version`` and ``$protocol`` (``next.partial.release.ReleaseScripts``), ``realtime`` 200 for ``$realtime`` and the ``ws`` chunk (``next.realtime.offer.RealtimeScripts``), ``stream`` 300 for ``$stream`` and the boundaries reader (``next.defer.payload.StreamScripts``), ``router`` 400 for ``$router``, the layouts block and the enclosure (``next.router.render.RouterScripts``), and ``scripts`` 500 for the third-party scripts (``next.scripts.ports.PageScriptsImpl``).
With none registered a page still renders, its payload holding only the context, ``$csrf`` and ``$chunks``.

``PagePass`` rewrites the HTML of a page render before ``collector_finalized`` fires, so the assets of the markup it adds reach the slots, and :ref:`topics-extending-page-passes` works through one.
It is a ranked list as well, ``page_passes``, keyed by ``name`` and run by ``priority``, and the partial area registers ``next.partial.layers.LayerPass`` there, which stashes the loading UI of each layer zone the links of the page open.

``ActionOwners`` answers the ``page.py`` of every directory whose files declare an ``@action``, the file whose rule such an action answers to.
The forms area imports ``next.pages``, so the body-source check :checkcode:`next.pages.E005` reads ``action_owners_slot`` rather than importing ``next.forms`` back, and a ``page.py`` with no body that serves an action passes.
The intercept check :checkcode:`next.partial.E013` and the ``render()`` refusal check :checkcode:`next.pages.E060` read the same slot, so a replaced binding moves these checks together.
:checkcode:`next.forms.E022` and :checkcode:`next.forms.W012` live in the forms area and read its registry directly.

``FormRoutes`` answers the URL patterns of every form backend.
The forms area imports ``next.pages``, which loads the URL checks, so those checks read ``form_routes_slot`` rather than importing ``next.forms.manager`` back.

``DeferralSink`` takes a deferred component call whose template context holds no sink of its own, and answers the text the render holds in its place.
``next.defer`` sits above the template tags and the render paths, so a component call and a render reach the assembled-inline sink through ``deferrals_slot`` rather than importing it.
``queue`` queues a job into the session of the response a ``deferring`` block opened and answers the loading wrapper, and outside such a block it renders the call in place.
``inline`` renders the call in place inside its settled wrapper.
``retry`` answers the token attributes a failed plain call retries with, or an empty string.
``assembled`` runs one render inside a ``deferring`` block, runs the jobs the render queued in parallel, and answers the render with every outcome spliced into its wrapper, the assets of each job merged into the collector before injection.
Callers go through ``render_deferred``, which renders plainly when no sink is bound.
A page render, a zone GET, a form re-render, a ``Patches`` context, and a ``next.testing`` render all reach it, while a page view opens its own block with the sink that asks the delivery policy.
When no sink is bound, a deferred component renders in place behind its error boundary, without a wrapper.

``ServerLoad`` answers the backlog of the deferred work of the process, the wait of the oldest queued job once it passes ``QUEUE_TIMEOUT``.
``next.router`` and ``next.defer`` are features that never import each other, so the shipped prefetch shed reads ``server_load_slot`` instead.
Callers go through ``server_backlog``, which answers ``None`` when no load is bound, and the router then sheds no prefetch.

``RouterStamp`` sets ``X-Next-Router: clear`` on the response of an action when the request logged in, logged out, cycled its session key, or called ``router_clear``, with the router on or off.
``next.router`` sits above ``next.forms``, so a form or ``@action`` response reaches it through ``router_stamp_slot`` rather than importing it.
Callers go through ``stamp_router``, which leaves the response untouched when no stamp is bound.

``ZoneMarking`` binds the active-link pass over the zone HTML an action response renders, so the zones it re-renders are marked for the page the form lives on, or for the path it is given.
``Patches.morph_url`` gives it the URL it renders the zones for, so its zones are marked for the address the envelope moves the browser to.
``next.router`` sits above ``next.forms`` here as well, so the action dispatch opens the block through ``zone_marking_slot`` rather than importing the router.
Callers go through ``marked_zones(request, path=None)``, which opens a block that marks nothing when no marking is bound.

``PendingAnswer`` answers a keyed form submission whose first run under the same key is still under way with the envelope that changes nothing.
``next.partial`` sits above ``next.forms``, so the idempotency guard of the action dispatch reads ``pending_answer_slot`` rather than importing it.
Callers go through ``pending_answer``, which answers an empty body when no answer is bound, and the guard then sets the ``409`` status, the ``Retry-After`` header, and ``private, no-store`` on the response.

``ServedPage`` picks the page that serves the zones a request names over a page and announces the refusal of an intercepting page.
``pick(request, page_path)`` returns the intercepting page whose zones the request names over ``page_path``, else ``page_path``, and renders nothing and asks no rule.
``refused(request, target, refusal)`` sends ``intercept_access_denied`` for the intercepting page over ``target`` that refused the request.
``next.partial`` sits above ``next.forms``, so the action dispatch reads ``served_page_slot`` to ask the intercepting page that serves a POST from its modal before the handler runs.

``PortSlot.peek`` answers the bound implementation, or ``None`` before the app is ready.
The lazy urlpatterns read the seo slot through it, so a concat built before ``NextFrameworkConfig.ready()`` leaves the seo routes out and caches nothing, and a URL resolved or reversed from an earlier ``ready()`` still works.

.. _ref-ports-clock:

The clock
---------

``Clock`` is the time the deadlines, timers and elapsed spans of the deferred runtime and of realtime read, so a deadline stamped in one area compares with the instant another area reads.
The async bridge, the deferred-job coordinator and its drivers, the request permits, the pool lane, the connection deadline guard, the batch loaders, the failure logs and the staticfiles finder all read it.
In realtime ``MemoryBroker``, the access rechecks, the presence schedule, the rate limits, the WebSocket deadlines and the Redis subscription rules read it.

A test clock never moves the waits below.

* The bounded join of a thread pool that shuts down stays on ``time.monotonic``.
* The heartbeat of an async SSE response and the watchdog of its stalled client stay on the clock of the event loop.
* The keys of ``RedisBroker``, its presence records and windows among them, expire by the time of the Redis server.
* A read of a Redis subscription ends by its own socket timeout, and the subscription rules compare the clock once it did.

Instants are seconds on one scale that only moves forward.

* ``now()`` answers the current instant.
* ``wait(future, until)`` blocks the calling thread until ``future`` is done or ``until`` passes, ``None`` for no bound.
* ``take(queue, until, wake)`` answers the next item of a ``queue.SimpleQueue``, raising ``queue.Empty`` once ``until`` passed, and ``wake`` puts an item on the queue that ends a blocking read.
* ``call_at(loop, at, callback, *args)`` runs the callback on an event loop once the instant ``at`` comes and answers a ``Timer`` whose ``cancel()`` drops it.

``SystemClock`` reads ``time.monotonic``, bounds each blocking wait by an OS timeout and never calls ``wake``, and converts each instant onto the clock of the loop for ``call_at``, so production waits and timers run as they would on the standard library alone.
``NextFrameworkConfig.ready()`` binds it to ``clock_slot``.
Callers go through ``current_clock()``, which answers the system clock before the app is ready, as the kernel drives coroutines without ``ready()``.
A driver of one deferred response, and the access check and the attendance of one realtime connection, read the clock once when they start and keep it to the end.
The rest of realtime asks for the bound clock at each use.

``next.testing.ManualClock`` is the clock a test moves by hand, see :ref:`ref-testing-clock`.
Wall-clock timestamps for people and peers stay on ``time.time``, the token clock of ``next.defer.tokens`` stays on whole Unix seconds, and durations reported to signals and logs stay on ``time.perf_counter``, except the ``duration`` of ``stream_unsubscribed``, which the bound clock measures.

Implementations
---------------

Each area binds its own implementation.
An implementation in the ``ports`` module of an area is a class that holds nothing but the delegation to the area's entry points.
Any other is a class, a function, or an object that another module already holds.

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Port
     - Implementation
     - Slot
   * - ``ActionOwners``
     - ``next.forms.ports.ActionOwnersImpl``
     - ``action_owners_slot``
   * - ``Clock``
     - ``next.ports.SystemClock``
     - ``clock_slot``
   * - ``DeferralSink``
     - ``next.defer.assembly.inline_sink``
     - ``deferrals_slot``
   * - ``FormRoutes``
     - ``next.forms.manager.form_action_manager``
     - ``form_routes_slot``
   * - ``PageScan``
     - ``next.pages.ports.PageScanImpl``
     - ``page_scan_slot``
   * - ``PageViews``
     - ``next.views.page_view``
     - ``page_views_slot``
   * - ``PendingAnswer``
     - ``next.partial.patches.unchanged``
     - ``pending_answer_slot``
   * - ``RouteAccess``
     - ``next.urls.ports.RouteAccessImpl``
     - ``route_access_slot``
   * - ``RouterStamp``
     - ``next.router.navigation.stamp_action``
     - ``router_stamp_slot``
   * - ``SeoRoutes``
     - ``next.seo.ports.SeoRoutesImpl``
     - ``seo_routes_slot``
   * - ``ServedPage``
     - ``next.partial.intercept.InterceptServing``
     - ``served_page_slot``
   * - ``ServerLoad``
     - ``next.defer.manager.defer_manager``
     - ``server_load_slot``
   * - ``Assets``
     - ``next.assets.ports.AssetsImpl``
     - ``assets_slot``
   * - ``TemplatePass``
     - ``next.views.containers.mark_containers``
     - ``template_pass_slot``
   * - ``ZoneMarking``
     - ``next.router.navigation.action_marking``
     - ``zone_marking_slot``

``next.apps`` binds every slot in the table in ``NextFrameworkConfig.ready()``, ahead of every step that imports user code.
The slot holds one implementation and the last ``set`` wins, so packages that wrap the same slot compose in ``INSTALLED_APPS`` order.
A project that owns the seam may instead set a subclass of the shipped implementation.
A page script provider or a page pass registered under a shipped name replaces it, see :doc:`/content/topics/extending`.

Public API
----------

.. automodule:: next.ports
   :members:

See also
--------

.. seealso::

   :doc:`apps` for the startup step that binds the slots.
   :doc:`seo` for the subsystem that implements ``SeoRoutes``.
   :doc:`/content/internals/overview` for where ``next.ports`` sits in the subsystem dependency graph.
