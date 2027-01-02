.. _ref-router:

Client router reference
=======================

Module summary
--------------

``next.router`` holds the server side of the client router.
It decides how far a navigation keeps the layouts on screen, digests the chrome of each layout, marks the navigation links of the current page, and tells the browser when to drop what it holds.
:doc:`/content/topics/router/index` is the guide, ``ROUTER`` is in :doc:`settings`, and the browser half is in :doc:`client`.

Every public name is importable from the package root.

.. code-block:: python

   from next.router import (
       ChromeDigest,
       ClientLayouts,
       Cut,
       CutKind,
       Divergence,
       LayoutKey,
       LoadShed,
       NavigationCut,
       ScannedLayout,
       ScannedPage,
       VerifiedCut,
       ZoneShed,
       navigation_rendered,
       router_backend_loaded,
       router_clear,
       router_cleared,
       zone_shed,
   )

Page declaration
----------------

``page.router(*, navigate=True, prefetch=True, snapshot=True)`` at the top of a ``page.py`` declares how the router treats its page.
``navigate=False`` answers every navigation with a hard load of the URL and refuses every prefetch.
``prefetch=False`` answers a prefetch ``204`` with an empty body before any render, and ``snapshot=False`` keeps the page out of the history snapshots.
The declaration binds its own page alone, the last call of a module wins, and an edited ``page.py`` that drops the call stops applying it once the module loads again.
It takes no effect on a page outside the protocol, see :ref:`ref-pages-protocol`.
A flag that is no bool raises :exc:`~django.core.exceptions.ImproperlyConfigured` and a call inside a function raises ``DeclarationOutsideModuleError`` when the module runs, while a call outside a ``page.py`` declares nothing and is reported by :checkcode:`next.router.E001`.

.. _ref-router-takeover:

Takeover rules
--------------

The router listens for clicks and ``GET`` form submits on the document and takes one over when every condition below holds.

- The click is a plain activation, the primary button with no modifier key on an ``<a href>`` whose ``target`` is empty or ``_self`` and which carries no ``download``, and no handler cancelled it first.
- The link carries no ``rel="external"``.
- The URL has the origin of the page, and it does not name a place on the page shown, the same path and query with a ``#`` part, an empty one such as ``href="#"`` included.
  A link to the page shown without a ``#``, such as ``href=""``, is taken over, and the router requests the page again and replaces the history entry.
- No ancestor of the link, the link included, carries ``data-next-router="off"``, ``data-next-layer``, ``data-next-merge``, ``data-next-fetch``, ``data-next-retry``, or a ``data-next-reload`` outside a zone or a boundary wrapper.
  The layer, pagination, boundary, and reload controls of :doc:`/content/topics/partial-rendering/index` and :doc:`/content/topics/boundaries/index` keep their own behaviour.
- The scope admits the URL, see :ref:`topics-router-scope`.
- The path starts with none of the excluded prefixes, which are the paths of ``STATIC_URL`` and ``MEDIA_URL``, under a scope other than ``"pages"`` the admin site when ``django.contrib.admin`` is installed and mounted, and every prefix ``ROUTER["EXCLUDE"]`` adds.
- The tab has not already learned that the URL answers no navigation envelope, see :ref:`topics-router-foreign`.

A ``GET`` form follows the same rules when its ``target`` stays in the page, it carries no ``data-next-action``, and its submit fills no zone of the page it is on.
A submit to the page the form is on that names a zone belongs to the ``forms`` bundle, see :ref:`topics-partial-rendering-filter`.
Until that bundle has loaded the browser sends such a submit.
The fields of a form the router takes become the query of the action URL.
Any other ``data-next-*`` attribute leaves the form to the router, so a form may carry ``data-next-persist``, ``data-next-scroll="preserve"``, or ``data-next-router`` itself.
The ``formmethod``, ``formtarget``, and ``formaction`` of the submit button win over the attributes of the form, and the name and value of the button join the query.
A ``POST`` form is never a navigation, and an action goes through :doc:`/content/topics/forms/index`.

The other ``data-next-*`` attributes a link may carry leave it to the router, and the link ends on the same page with the router on or off.
A link carrying ``data-next-confirm`` is taken over once the prompt is accepted, and a refused prompt cancels the click before the router sees it.
A ``data-next-target`` without ``data-next-merge``, and a link inside a polled or reloading zone, navigate as any other link.

Until the page is idle the router runs without its ``intent`` bundle, so a navigation before then sends its request at the click with no prefetch, see :doc:`/content/topics/router/browser`.
Scroll, focus, and snapshots never miss a navigation, because they ship in the router bundle itself.

Cut and digest
--------------

``ROUTER["CUT"]`` names the cut and ``ROUTER["DIGEST"]`` the digest, each built once per process and again after a settings reload, see :doc:`/content/topics/router/layouts`.

.. autoclass:: next.router.NavigationCut
   :members: cut, foresees

.. autoclass:: next.router.VerifiedCut
   :members: cut

.. autoclass:: next.router.ChromeDigest
   :members: normalise, digest, source_stable

The default normalisation leaves out every top-level zone but one that wraps the slot, the ``{% metadata %}`` head tags, and the placeholders the asset injector fills.
It also drops every ``nonce`` attribute and the marks of the active links, and empties the ``value`` that follows ``name="csrfmiddlewaretoken"`` inside the same tag.
Every other per-render value stays in the digest and makes the layout diverge, see :doc:`/content/topics/router/layouts`.
The digest is a blake2b digest of 8 bytes, written as 16 hex characters, and the root layout carries two in a row, the part up to the end of its ``<body>`` start tag and the rest.

Zone shed
---------

``ROUTER["SHED"]`` names the class that decides whether a prefetch or a safe zone read yields to the work the process already holds, built once per process and again after a settings reload.
A request it sheds answers ``429`` before any render, with ``Retry-After`` in whole seconds and at least one, and sends ``zone_shed``.
A zone request with an unsafe method, such as a form ``POST``, is never shed.

.. autoclass:: next.router.ZoneShed
   :members: waited

.. autoclass:: next.router.LoadShed
   :members: waited

``LoadShed`` reads the server load of the ``next.ports`` slot that ``AppConfig.ready()`` binds to the pool of deferred boundaries, which reports a backlog once the oldest queued job has waited past ``DEFER["EXECUTOR"]["QUEUE_TIMEOUT"]``.
Without that slot bound nothing is shed.
The pool sees only deferred work, so a project whose request threads saturate first names a subclass that reads its own measure, the request and the page file of the request at hand.

Manager
-------

``next.router.manager.client_router`` is the process-wide ``ClientRouterManager``.
``cut()``, ``digest()``, and ``shed()`` return the backends, each built on first use.
``entry(request)``, ``speculation(request)`` and ``document(request)`` return the encoded ``$router`` entry, the encoded rules, or both for the table of that visitor, read once per document and built once per script prefix, URLconf, and digest of the table, the least recently read of 128 dropped first.
A URLconf whose addresses move with the language, through ``i18n_patterns`` or a translated route, builds them once per language too, so every URL they hold is the one of the language of the page.
``forget()`` drops them when the settings or the routes reload, and a forked worker runs it on its own, since the manager registers ``forget`` with ``next.caches.FORK``.
Each build sends ``router_backend_loaded`` once per backend, with the one ``ROUTER`` key it was built from as ``config``.

.. autoclass:: next.router.manager.ClientRouterManager
   :members: cut, digest, shed, entry, speculation, document, forget

Value objects
-------------

.. autoclass:: next.router.CutKind
   :no-special-members:

.. autoclass:: next.router.Divergence
   :no-special-members:

.. autoclass:: next.router.Cut

.. autoclass:: next.router.LayoutKey

.. autoclass:: next.router.ClientLayouts

.. autoclass:: next.router.ScannedPage

.. autoclass:: next.router.ScannedLayout

``ScannedPage.layouts`` holds one ``ScannedLayout`` per layout of the page, outer first, each with its ``ident``, its ``digest``, the bounds of its slot, and the digest of its head part for the root layout.
A navigation declares at most 32 layouts, and the server reads a longer declaration as none.

Active links
------------

``ROUTER["ACTIVE_LINKS"]["PASS"]`` picks where the server marks the links of ``ROUTER["ACTIVE_LINKS"]["CONTAINERS"]``.
``"template"`` compiles each container a template spells into a node that marks its own output, a container whose source is text alone read once at compile time, and keeps the pass over the whole document for a page whose containers the source cannot show.
``"document"`` runs the pass over every rendered document.
A page view skips the pass for a page whose templates can open no container, see :ref:`ref-views-plan`, and the pass is built again once the merged ``ROUTER`` mapping changes.
The marks are ``aria-current="page" data-next-current="page"`` for the current page and ``data-next-current="ancestor"`` for an ancestor, see :doc:`/content/topics/router/active-links`.

Clearing the router
-------------------

.. autofunction:: next.router.router_clear

The framework calls it with the reason ``login`` from ``user_logged_in``, ``logout`` from ``user_logged_out``, and ``session`` for a request whose session key changed, the signed-cookie engine left out.
A login and a logout call it whether the router is on or off.
A changed session key is found as the response is stamped, which with the router off happens for the answer of an action alone.
The first call of a request wins, and each request that clears sends ``router_cleared`` once.

Signals
-------

``navigation_rendered``, ``zone_shed``, and ``router_cleared`` are sent with ``Signal.send_robust``, and only while a receiver is connected.
The submodules of the ``next.router.navigation`` package send them, with its ``Routing`` class as the sender.
``router_backend_loaded`` is sent by the manager with the backend class as the sender.
:doc:`signals` lists their arguments.

The wire
--------

A navigation is a ``GET`` of the page URL with these request headers.

.. list-table::
   :header-rows: 1
   :widths: 26 74

   * - Header
     - Meaning
   * - ``X-Next-Request: 1``
     - The partial switch every navigation carries.
   * - ``X-Next-Navigate: 1``
     - Marks the request as a navigation, answered as one only while ``ROUTER["ENABLED"]`` holds.
   * - ``X-Next-Layouts``
     - The chain on screen, one ``id.digest`` per layout, outer first, comma separated, an id being 16 hex characters and a digest 16 or 32.
       A value past 32 entries or past 1 KB, or one that does not parse, counts as no declaration.
   * - ``X-Next-Prefetch``
     - Marks the navigation as a prefetch.
       ``1`` asks for the shell of the page, with no deferred job run and no stream.
       ``full`` is sent at the press of a link and asks for the page as a navigation gets it, jobs run and the answer streamed when the server can stream.
       ``request.next.depth`` is ``PrefetchDepth.SHELL`` or ``PrefetchDepth.FULL`` accordingly.
   * - ``X-Next-Origin``
     - The path and query of the page the navigation leaves, the one under the layers open over it, or the target itself on Back and Forward.
       It decides between pushing and replacing the history entry and, under ``ROUTER["INTERCEPT"] = "links"``, whether a link to an intercepted page opens its layer and which intercept serves it, by the page that path resolves to.
       A value that is no same-site path is ignored.
   * - ``X-Next-Version``
     - The asset version the browser holds, answered ``409`` when it differs from the server's.
   * - ``X-Next-Protocol``
     - The wire protocol the runtime speaks, answered ``409`` when it differs from the server's.
   * - ``Accept``
     - ``text/event-stream`` first when the browser can read a streamed navigation.

The answer is a patch envelope, or an event stream that opens with one, and its top-level fields add the entries below.

- ``layouts`` holds ``[id, digest, response_id]`` per layout of the new chain, with a ``null`` response id for each kept one.
- ``root`` holds the id of the root layout.
- ``nonce``, ``scripts``, and ``consent`` carry the nonce, the scripts, and the consent state of the page.
- ``shared`` tells whether a shared cache may store the document of the page.

A prefetch answer that skipped no deferred job and left no client-trip boundary also carries ``complete: true``, whatever its depth, and the navigation after it applies that answer without a request of its own.
A navigation after any other prefetch answer, or one whose prefetch is still in flight, sends its request at the click, see :doc:`/content/topics/router/prefetch`.
The click after a press adopts the response of the press as its navigation.
A prefetch answer may be shown with no further request, see :ref:`topics-router-prefetch-visits` for what that means for code that acts on a visit.
A slot morph targets ``{"slot": id}``, a body morph ``{"body": true}``, and a hard load is a ``visit`` operation.

.. list-table::
   :header-rows: 1
   :widths: 26 74

   * - Answer
     - When
   * - ``200`` envelope
     - A navigation or a prefetch the page rendered.
   * - ``200`` ``visit`` envelope
     - A page that declares ``navigate=False``, a path that opens with ``//``, or a ``render()`` that returns a response of its own other than a redirect or an error.
       A rendered page gets one too when its root layout or the head of that layout differs from the one on screen, or when the swap would drop a script the page runs.
       A redirect past a login, a logout, a changed session key, a ``router_clear`` call, or a rotated CSRF token gets one too, with the cookies of the redirect and every header that does not describe its body.
   * - ``200`` ``layer.open`` envelope
     - A navigation to a page an intercept targets from a page below the host of that intercept, under ``ROUTER["INTERCEPT"] = "links"``.
   * - ``200`` event stream
     - A navigation of a page whose ``stream`` boundaries follow the envelope.
   * - ``204``
     - A prefetch of a page that declares ``prefetch=False`` or ``navigate=False``, or a prefetch that would open the layer of an intercept under ``ROUTER["INTERCEPT"] = "links"``.
   * - ``403``
     - ``Sec-Fetch-Site`` names anything but ``same-origin``.
   * - ``409``
     - ``X-Next-Version`` names another asset version, or ``X-Next-Protocol`` another wire protocol.
   * - ``429``
     - A prefetch ``ROUTER["SHED"]`` sheds, by default while the pool queue of deferred boundaries lags past ``DEFER["EXECUTOR"]["QUEUE_TIMEOUT"]``, with ``Retry-After`` in whole seconds.
   * - ``3xx``
     - Any other redirect the page or its access rules answered with, which the browser fetch follows.
   * - ``4xx`` or ``5xx`` envelope
     - An error the page or its access rules answered with, a raised ``Http404`` aside, the error page replacing the body under the status it carries.
       An error response that streams, or one with an inline script the swap would not run, is sent as it is.
   * - ``404``
     - A raised ``Http404``, answered by Django as a ``text/html`` page with no header of the framework, which the router shows in place.

The page access check comes first, so these answers reach only a visitor the page admits, and a page outside the protocol gives none of them.
Every answer but that 404 is sent ``private, no-store`` and carries ``Vary`` over the partial headers, ``X-Next-Navigate``, ``X-Next-Layouts``, and ``X-Next-Prefetch`` included.
Under ``DEBUG`` a rendered navigation names its cut in the ``X-Next-Navigate`` response header.

``X-Next-Router`` carries the directives of a response, comma separated.
``clear`` drops every snapshot and every prefetched answer the browser holds, and ``no_snapshot`` keeps the page out of the snapshots.
A page sends both only while the router is on, and the answer of an action carries ``clear`` with the router off as well, since the runtime reads the end of a session from it.
A document cannot read its own headers, so a routed document of a page that declares ``snapshot=False`` also carries ``"snapshot": false`` in its ``$router`` payload entry.

Payload entries
~~~~~~~~~~~~~~~

A routed document carries the ``$router`` entry in its init payload, and right before the init script a ``<script type="application/json" data-next-layouts>`` block holding ``[id, digest, response_id]`` per layout of the document, outer first, which the router reads its chain from.
The init script carries ``data-next-init`` whatever ``init_template`` spells, so the router finds it in a foreign document by the mark alone.

``$router``
   The settings the browser reads.
   ``scope``, ``exclude``, ``foreign``, ``prefetch``, ``prefetch_delay``, ``prefetch_ttl``, ``prefetch_shell_ttl``, ``prefetch_entries``, ``press``, ``snapshots``, ``progress``, ``progress_delay``, ``transitions``, and ``intercept`` copy the ``ROUTER`` keys of the same name.
   The string choices are the values of ``RouterScope``, ``PrefetchMode``, ``PressMode``, ``ForeignMode``, and ``InterceptMode`` of ``next.conf.router``.

   ``exclude`` lists the derived prefixes of ``STATIC_URL`` and ``MEDIA_URL`` first, and under a scope other than ``"pages"`` the admin site, at its address in the URLconf of the request.
   Under ``"pages"`` the route table bounds the router, so no document names the admin.
   ``routes`` stands in place of ``scope`` under the ``pages`` scope and holds the URL of the route table of the visitor, ``null`` while the URLconf of the request does not include ``next.urls``.
   The integers ``prefetch_ttl``, ``prefetch_shell_ttl``, and the other second counts are written without a fraction when they are whole.
   The most layouts a navigation declares, ``32``, is ``next.router.markers.MAX_LAYOUTS``, which the runtime reads from its generated protocol module.

   ``links`` lists the active-link containers and ``homes`` the home paths, both ``null`` while active links are off.
   ``boundaries`` and ``intent`` hold the URLs of the boundaries and the intent bundles when the page resolves them.
   ``type`` names the content type of a partial backend whose answers are not the stock one, and ``snapshot`` is ``false`` for a page that refuses snapshots.

.. _ref-router-route-table:

Route table
~~~~~~~~~~~

``next.urls`` serves the route table of the requesting visitor at ``_next/routes/<digest>/``, URL name ``next:routes``, as ``application/json``.
The digest is the first eight hex characters of the SHA-256 of the body, which the answer caches ``public, max-age=31536000, immutable`` while every row shows to everyone and ``private, max-age=31536000, immutable`` otherwise, and a request naming another digest gets the table of the visitor with ``private, no-cache``.
The view is marked with ``open_view``, so ``LoginRequiredMiddleware`` lets a visitor who is not signed in fetch their table and ``manage.py permissions`` prints it ``public``.
The view answers 404 while ``ROUTER["ENABLED"]`` is off or ``ROUTER["SCOPE"]`` is other than ``"pages"``, since no document names a table then.
No row stands for a page outside the protocol or for a route of an ``AdminSite``, under any form.
The body holds ``base``, ``slash``, and ``routes``.
``base`` is the script prefix, ``slash`` tells whether ``APPEND_SLASH`` and ``CommonMiddleware`` redirect a path without its slash, and ``routes`` holds one string per row in resolution order.

A row opens with ``+`` for a route the router owns, ``next.urls.scope.PAGE_ROW``, or ``-`` for a route that is no page, and goes on with a regex over the path past the script prefix that JavaScript and Python read alike, closed by ``$`` for a whole route.
A ``+`` row matches exactly the paths Django sends to its route, and a ``-`` row matches those paths or more.
A route the table cannot carry, a page among them, is a ``-`` row over its literal start, see :ref:`ref-router-table-carry`.
A route that is no page is left out only when no later page may take a path from it and, while ``slash`` holds, no page may take that path with the slash appended.
A row shows only when ``ROUTE_VISIBILITY`` admits the visitor, by default one whom the part of the page rule read without a row admits to any one page the row stands for, and the routes that are no page are pruned against the pages left, see :ref:`topics-router-visitor-table`.

The client decides no path longer than ``next.urls.scope.LONGEST``, 512 characters with the script prefix, and no path holding a control character or a line separator.
``next.urls.scope.route_scope()`` returns the table of every page of the active URLconf and script prefix as a ``RouteScope``, whose ``owns(path)`` decides a path past the prefix as the browser does.
``next.urls.scope.stranded_pages(urlconf=None)`` lists the pages of a URLconf, the active one by default, that the router loads as documents.
``next.urls.scope.visitor_scope(request)`` returns the table that visitor gets, held per answer of ``RouteVisibility.held()``, and ``None`` reads as a visitor who is not signed in.
``RouteVisibility`` and its default ``PageRuleVisibility`` are exported from ``next.urls``, see :ref:`topics-router-visibility`.
``PageBackend.serves_page(pattern)`` answers ``True`` for a page, ``False`` for a route that is no page, and ``None`` when the backend cannot tell, which the table lists as owned when it carries the route exactly.

.. _ref-router-table-carry:

What the table carries
~~~~~~~~~~~~~~~~~~~~~~

The router bundle fetches the table once as it boots.
A click or GET form that the table decides waits for it, then visits a page in place and loads anything else as a document, and a later activation supersedes the wait.
A table that answers outside ``2xx`` or holds anything but a route table loads such a waiting activation as a document, leaves every later link outside ``data-next-router`` to the browser, and makes the router fire ``partial:error`` with the kind ``asset`` and the URL of the table.
The first row that matches a path decides, as Django resolves it, and a path without its trailing slash is read again with one while ``slash`` holds.

The table carries a route exactly when it can, and otherwise errs toward a document, never toward a plain view.

- The built-in converters ``str``, ``int``, ``slug``, ``uuid`` and ``path`` read as their own patterns, and so do the language prefixes of ``i18n_patterns``.
- A converter of its own and a ``re_path()`` regex are carried when they use only syntax Python and JavaScript read alike, namely literals, ``.``, classes of ASCII characters and ranges, groups, alternation and quantifiers.
  ``\d``, ``\w``, ``\s``, and ``\b`` are not carried, and neither are lookarounds, backreferences, inline flags, and characters outside ASCII.
  Python reads the classes over Unicode and JavaScript over ASCII.
- A ``re_path()`` regex has to open with ``^`` or ``\A``, unless it ends an endpoint with ``$``, because Django otherwise finds it anywhere in the path.
- The prefix of an include is carried when its match can end in one place only, a literal, a language prefix, or a ``path()`` route whose ``str``, ``int``, ``slug`` or ``uuid`` converters each stand before a literal character their pattern does not match, as in ``<int:id>/``.
  Django does not go back into a prefix whose include holds no match, while a regex would.
- A route with more than two repeats that cross a slash, such as three ``path`` converters, or with more than two repeats within one segment, is not carried, so no table row backtracks for long on a long link.

A route the table cannot carry stands as a route that is no page, for every path under its literal start.
Its page loads as a document, and so does a page after it under the same start, and :checkcode:`next.router.W007` names each such page with the reason.
A converter of its own whose ``to_python()`` raises ``ValueError`` for a value its pattern matched passes the path on to the next route, which the table cannot see, so the router still takes that link.

Speculation Rules
~~~~~~~~~~~~~~~~~

While ``ROUTER["SPECULATION"]`` names a usable eagerness, every routed document carries one ``<script type="speculationrules">`` in its head, with the CSP nonce of the response.
It holds a single ``prefetch`` rule at that eagerness over the same-origin links the router does not own.
Those are the links on or inside ``[data-next-router=off]`` or a ``[data-next-reload]`` that is no zone and no boundary wrapper, the links under an excluded prefix, and under the ``opt_in`` scope the links outside every ``[data-next-router]``.

Under the ``pages`` scope the rule also requires a link to match the URL pattern of a page route of the table of the visitor and none of a route that is no page, and a table without a page route emits no rules.
A page pattern reads a built-in converter as a whole segment, and a ``path`` converter, a converter of its own, or a regex as ``*``.
It reads a language prefix as the alternation of its codes, ``{(de|fr)/}?``, so it may be wider than the page.
The routes it leaves out therefore come from every route of the URLconf whose literal start meets that of a page, and, while ``APPEND_SLASH`` redirects and a page pattern may match a path without its slash, each of them without its trailing slash as well.

A link on or inside ``[data-next-layer]``, ``[data-next-merge]``, ``[data-next-fetch]``, ``[data-next-retry]``, ``[data-next-confirm]``, or ``[data-next-prefetch=off]`` is left out, the selector ``next.router.speculation.GUARDED`` holds.
The rules are built and held with the ``$router`` entry, and again once a setting they read changes, see :doc:`/content/topics/router/prefetch`.

.. seealso::

   :doc:`/content/topics/router/index` for the guide.
   :doc:`views` for the ``NAVIGATE`` route and the purpose of a request.
   :doc:`ports` for ``RouterStamp``, which sets ``X-Next-Router`` on a form action response.
   :repo:`markdown-blog <tree/main/examples/markdown-blog>` for the viewport prefetch and :repo:`observability <tree/main/examples/observability>` for the press of a link, see :doc:`/content/misc/examples`.
