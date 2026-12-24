.. _topics-router:

Client router
=============

The client router turns a click on a same-site link into a fetch of the next page, then swaps in only the part that changed.
The layouts the old and the new page share stay on screen, with their scroll positions, open menus, typed values, and running media.
A navigation the router cannot serve becomes an ordinary page load.
The router ships on by default, needs no markup, and degrades to plain links when JavaScript is off.
A script bound to ``DOMContentLoaded`` runs once per document rather than once per navigation, so page scripts follow the idioms of :doc:`/content/topics/partial-rendering/co-located-js`.

Every navigation renders the target page exactly as a document request would, through the same view, the same access rules, and the same context callables.
The router changes only what travels back and what the browser does with it.

.. contents::
   :local:
   :depth: 1

.. _topics-router-minimum:

Minimum to know
---------------

A project that keeps the router defaults needs the terms below.

- A :term:`layout` the old and the new page share stays on screen, and the navigation swaps what lies inside it, see :doc:`layouts`.
- A :term:`prefetch` fetches a page once the pointer rests on its link or the link gains focus, and a page whose context code acts on a visit turns it off, see :doc:`prefetch`.
- An :term:`active link` carries ``aria-current="page"`` when it points at the current page, see :doc:`active-links`.
- ``data-next-router="off"`` on an element keeps every link inside it a plain link, see `Opting out`_.

The chrome digest, the route table of a visitor, the press of a link, intercepted links, and the extension seams are advanced, and the sections below cover each one.

.. _topics-router-design:

How the router is built
-----------------------

The deepest shared layout
~~~~~~~~~~~~~~~~~~~~~~~~~

The file router knows the layout chain of every page, so the server can tell what two pages share.
The browser declares the chain it shows, one layout id and chrome digest per layout, and the server sends the slot of the deepest layout whose id and digest match from the root.
A layout is kept only when its rendered chrome matches, so the browser never keeps chrome the new page would draw differently.
A page that keeps no layout morphs its body in place, see :doc:`layouts` for every outcome.

The design has these costs.

- The server still runs the access rules and context callables of the page on every navigation, and it draws the kept slot alone only when every layout of the chain holds fixed chrome, see :doc:`/content/internals/router-pipeline`.
- A value that changes per page or per render in the chrome, such as the request path or a CSRF token in a ``<meta>`` tag, makes its layout diverge, and the navigation cuts at its parent.
- Every layout carries slot markers while the router is on, and a layout whose placeholder cannot carry them is reported by :checkcode:`next.router.E002`.

A route table per visitor
~~~~~~~~~~~~~~~~~~~~~~~~~

The router decides at the click whether a URL belongs to a page, without a request per link, so the browser holds the URLconf as a route table.
A table that listed every page would show a stranger the routes behind a login or a permission.
Each visitor therefore gets the table of the pages their access opens, see `The table of a visitor`_.

The design has these costs.

- The browser fetches a table once and caches it without expiry under the digest of its content, and visitors who hold the same access share one table and one digest.
- A table that differs per visitor is sent ``private``, so a shared cache stores only the table every visitor gets, and a document a shared cache may store names the table of a visitor who is not signed in.
- The table shows the URL shape of every page the visitor may open and of each route in front of one.
- A page the table hides or cannot carry loads as a document instead of a navigation.
- After a sign-in through the router the table of the old session stays until the next document, so a page it lacks loads as a document once.

When a link is taken over
-------------------------

Ordinary links need no configuration.
A plain click on a same-origin link to a page of the file router becomes a navigation, and so does a ``GET`` form that submits to one.
Everything else loads as the browser would load it, as in the cases below.

- A click with a modifier key, or on a link with ``download``, ``rel="external"``, or a ``target`` other than ``_self``.
- A link to another origin, or a jump to a fragment of the page shown.
- A link inside ``data-next-router="off"``, and the layer, pagination, boundary, and reload controls of :doc:`/content/topics/partial-rendering/index`.
- A path under ``STATIC_URL``, ``MEDIA_URL``, or a prefix of ``ROUTER["EXCLUDE"]``, and under a scope other than ``"pages"`` the admin site.
- A link to a plain Django view under the default scope.
- A ``POST`` form, which goes through its action in :doc:`/content/topics/forms/index`.

:ref:`ref-router-takeover` lists the exact conditions for links and forms, the ``data-next-*`` attributes included.

.. _topics-router-scope:

Which URLs the router owns
--------------------------

``ROUTER["SCOPE"]`` decides which same-origin URLs the router takes over.

``"pages"``, the default
   Only a URL a page of the file router answers, as the route table of the visitor lists it.
   A link inside an element carrying ``data-next-router`` is owned whatever the table says.

``"all"``
   Every same-origin URL.
   A URL that answers no envelope costs one request before its document loads, see `Answers that are no envelope`_, and :ref:`ref-system-checks` warns with :checkcode:`next.router.W006` while the URLconf serves routes that are no page.

``"opt_in"``
   Only a link inside an element carrying ``data-next-router``.

A page outside the protocol and a route of an ``AdminSite`` have no row in the table, so a link to one loads as a document, see :ref:`ref-pages-protocol`.
Under ``"pages"`` the ``exclude`` setting of the browser does not name the admin either, since the table bounds the router.
Beside a catch-all page the router claims such an address as a path of that page and fetches it.
An admin page then costs a second request for its document, a hover prefetch sends a ``GET`` to it, and a link to it inside ``data-next-router`` needs ``data-next-router="off"``.

A route reload, a new page in development or a deploy, changes the digest, so the next document names the new table.
A tab that still holds the old table loads a new page as a document, and a removed page answers outside ``2xx`` and loads hard as well.
A URLconf that does not include ``next.urls`` has no table, so the router owns no URL there.

A page backend that is not the file router tells its routes apart through ``PageBackend.serves_page()``.
The default answers yes for a view the file router built and ``None`` for any other, and the router owns a ``None`` route the table carries exactly, so its first click sends a request and a URL that answers no envelope loads hard as under ``"all"``.
A backend that knows a route is no page answers ``False``.

The table carries a route exactly when it can, and otherwise errs toward a document, never toward a plain view.
A route it cannot carry, such as a ``re_path()`` regex with ``\d``, loads its pages as documents, and :checkcode:`next.router.W007` names each such page with the reason.
A built-in converter, a regex with ASCII classes such as ``[0-9]`` in place of ``\d``, or ``data-next-router`` on the links brings it back.
:ref:`ref-router-table-carry` lists what the table carries.

.. _topics-router-visitor-table:

The table of a visitor
~~~~~~~~~~~~~~~~~~~~~~

The table lists only the pages the visitor may open, judged by the part of each page rule that reads no row, so a stranger learns no route of a page behind a login or a permission.

- A visitor who is not signed in gets the pages that ask no login, those under ``page.public()`` and, while no default login is on, those that declare nothing.
- A signed-in visitor also gets the pages that ask a login and the pages whose model permissions they hold.
  A permission on the row a URL names reads as the login alone, since the row is unknown until the page loads it.
- A page whose ``page.py`` chain fails to import shows to no one.
- A route the table cannot carry stands over its literal start only for a visitor who may open one of its pages, so the start of a hidden page never shows.
  A cut include that also holds a view that is no page shows to everyone, and one holding several pages shows to a visitor who may open any one of them.
- A route that is no page stays only while a page the visitor gets may take a path from it, which the router needs to load that path as a document.
  A view of the project carries no rule the framework can read, so such a route is judged by the pages around it and not by its own access.
- A route of a page backend that only guesses a page shows to everyone, since its rule is unknown.

A page left out of the table loads as a document, and a page the visitor cannot open answers its login redirect or its ``403`` either way.
When a later page of the table matches the path of a hidden page too, such as a catch-all, the router claims the path and fetches it, follows the login redirect of the hidden page to the login page, or shows its ``403`` in place, see `Answers that are no envelope`_.
The table keeps no row of the hidden page to stop it, since that row would show its route.
:ref:`ref-router-route-table` records the endpoint and the cache headers of the table.

.. _topics-router-visibility:

Choosing the rows yourself
~~~~~~~~~~~~~~~~~~~~~~~~~~

``NEXT_FRAMEWORK["ROUTE_VISIBILITY"]`` names the class that decides which rows a visitor gets, ``"next.urls.PageRuleVisibility"`` by default.
A project whose pages answer to roles, or to rules a permission backend such as ``django-rules`` judges, writes its own subclass of ``next.urls.RouteVisibility`` with the methods below.

``gate(row)``
   Returns who gets a ``ScopeRow``, ``True`` for everyone, ``False`` for no one, or a set of sets of names.
   A visitor who holds every name of any one of those sets gets the row, so a row standing for several pages names one set per page.
   ``row.files`` names the ``page.py`` of every route the row stands for, and is empty for a route of no page file.
   The gates are read again whenever a page module reloads, so a gate follows the code and never a visitor or the database.

``held(request, sets)``
   Returns the sets of ``sets`` the visitor of ``request`` holds, and ``request`` is ``None`` for a visitor read as signed out.
   ``sets`` lists each set a gate of the table names, once.
   The table is held per answer, so two visitors holding the same sets share one table and one digest.

.. code-block:: python
   :caption: myproject/visibility.py

   from next.urls import RouteVisibility

   class RoleVisibility(RouteVisibility):
       def gate(self, row):
           staff = any("staff" in file.parts for file in row.files)
           return frozenset({frozenset({"staff"})}) if staff else True

       def held(self, request, sets):
           user = getattr(request, "user", None)
           roles = {"staff"} if getattr(user, "is_staff", False) else set()
           return frozenset(names for names in sets if names <= roles)

The gate decides only what the table shows, so a page still answers its own access.
:checkcode:`next.urls.E023` reports a ``ROUTE_VISIBILITY`` path that names no usable ``RouteVisibility`` subclass.

.. _topics-router-foreign:

Answers that are no envelope
----------------------------

A URL the router takes over may answer with something other than a navigation envelope, such as a file download or a view outside the page tree, which happens under ``"all"``, inside a ``data-next-router`` element, or for a route a backend could not tell apart.
``ROUTER["FOREIGN"]`` decides what the browser does with such an answer.

``"hard"``, the default
   The URL loads as a new document on that click.
   The tab remembers the final path and query in ``sessionStorage``, the fifty most recent, so a later link to it is left to the browser at once instead of being fetched twice.
   The list is emptied whenever the router drops its snapshots, see :doc:`browser`.

``"extract"``
   A ``text/html`` answer is read in the browser instead.
   The router reads the layouts block of the document, keeps the deepest layout whose id and digest match the chain on screen from the root and morphs its slot, or morphs the body when none matches, then updates the address and the title and loads the stylesheets and the ``src`` scripts the document lists.
   Later navigations to the same path fetch it as a plain document for the rest of the life of the page.
   Every such stylesheet and script must carry the nonce of the init payload of the document, or none when the document has no nonced payload, and a page shown under a CSP nonce reads only a document whose payload carries one too, so any other answer loads hard.
   An answer of any other type loads hard and is remembered as under ``"hard"``.

An error page is shown in place under both modes, while the ``409`` of another asset version and a redirect to another origin load hard.
None of these answers is remembered.

.. _topics-router-intercept:

Links to intercepted pages
--------------------------

An intercepting route opens a page as a layer over another one, see :ref:`topics-file-router-intercepts`.
``ROUTER["INTERCEPT"]`` decides whether a plain link to such a page opens the layer.

``"opt_in"``, the default
   Only a ``data-next-layer`` link opens the layer, and a plain link to the URL navigates to the target page.

``"links"``
   A navigation to a page an intercept targets is answered before any render with a ``layer.open`` operation instead of the page when it starts from a page below the host of that intercept, the directory that holds its marked directory.
   ``feed/(..)photo/[int:photo]/`` opens the layer from ``/feed/`` and from the pages below ``feed/``, and a link to the same photo from any other page navigates to the photo page.
   When several intercepts of one target hold the page the navigation starts from, the one whose host lies nearest to that page wins.
   The operation names the URL and the first zone that intercept serves, so the browser opens the layer over the page shown and loads that zone of the target into it, as a ``data-next-layer`` link would.
   The zone request that follows runs the joined access rule of the intercept, see :ref:`topics-access-intercepts`.
   A navigation from the target URL itself, from a page outside every host, or one whose ``X-Next-Origin`` resolves to no page renders the page.
   An origin page whose access raises ``Http404`` for the visitor counts as no page, so its guard steps run on a navigation that would open the layer.
   A prefetch that would open the layer is answered ``204``, and a prefetch from any other page renders the target as a navigation does.
   A ``data-next-layer`` link picks the intercept by its zone name alone, wherever it sits.

Opting out
----------

A link or a region opts out with ``data-next-router="off"`` on itself or on any ancestor.

.. code-block:: jinja
   :caption: layout.djx

   <footer data-next-router="off">
     <a href="/legal/">Legal</a>
   </footer>

``ROUTER["SCOPE"] = "opt_in"`` takes over only the links inside an element with ``data-next-router``, a fit for a project that adopts the router one section at a time.
A prefix in ``ROUTER["EXCLUDE"]`` keeps a whole URL space out, such as a section of pages that should load as documents.

A page opts out on the server with ``page.router(...)`` at the top of its ``page.py``.

.. code-block:: python
   :caption: pages/checkout/page.py

   from next import page

   page.router(navigate=False)

``navigate=False``
   Every navigation to the page is answered with a hard load of its URL, before any render, and a prefetch of it is refused as ``prefetch=False`` refuses one.
   A page whose markup or scripts assume a fresh document uses it.

``prefetch=False``
   A navigation request marked as a prefetch, ``X-Next-Prefetch: 1`` or ``X-Next-Prefetch: full``, is answered ``204`` with an empty body before any render, and the browser asks no more for the life of the page, see :doc:`prefetch`.
   A page whose context callables act on a visit, such as counting a view or consuming a one-time link, uses it.

``snapshot=False``
   The page is kept out of the history snapshots described in :doc:`browser`, so Back to it always shows a fresh render.
   A page that shows data which must never reappear from memory uses it.

Each flag defaults to ``True``, and a page with no call keeps them all.
The last call of a module wins, an edited ``page.py`` that drops the call stops applying it once the module loads again, a value that is no bool or a call inside a function raises when the module runs, and a call outside a ``page.py`` declares nothing and is reported as :checkcode:`next.router.E001`.

Testing
-------

``NextClient.navigate`` performs a navigation the way the browser does, declaring the layouts the origin page shows, and returns the envelope with the cut the page view chose.

.. code-block:: python
   :caption: tests/test_navigation.py

   from next.router import CutKind
   from next.testing import NextClient

   def test_the_docs_keep_their_layout() -> None:
       navigation = NextClient().navigate("/docs/install/", origin="/docs/")
       assert navigation.kind is CutKind.SLOT
       assert len(navigation.kept) == 2

``kept`` names the layouts that stay on screen, ``diverged`` the first one that did not match, and ``envelope`` the patches the client applies, see :doc:`/content/ref/testing`.

The pages of this guide
-----------------------

:doc:`layouts`
   Layout identity, the slot markers, the verified cut and its outcomes, what makes a layout diverge, the kept zones of the chrome, streamed navigations, and the backends behind the cut.

:doc:`browser`
   The router bundles, and which answer leads the page when a form, a link, and a prefetch cross.
   The history, with the scroll, the snapshots, and when they are dropped.
   Persisted elements, view transitions, page stylesheets, and scripts in navigated HTML.
   Focus and announcements, the progress and pending marks, the events, and the ``Next.router`` API.

:doc:`prefetch`
   The intent prefetch and the press of a link, their modes and limits, what a prefetch renders, the server's refusals, and the Speculation Rules for the links the router does not own.

:doc:`sessions`
   How a login, a logout, and a changed session key clear the router, redirects that ride a full load, ``router_clear``, prefetch refusals, and the caching and security guarantees of a navigation.

:doc:`active-links`
   The marks the framework writes on navigation links to the current page and its ancestors, with the router on or off.

.. _topics-router-extending:

Extending the router
--------------------

The router is open where a project decides which URLs it owns and how a page answers, and closed where the browser and the server agree on a navigation.
The seams below are documented under :doc:`/content/ref/index`, so each one is public API as :doc:`/content/misc/project-status` defines it.

``ROUTER["CUT"]``, ``ROUTER["DIGEST"]``, and ``ROUTER["SHED"]``
   Name the classes that decide how far a navigation keeps the layouts on screen, how a layout is digested, and when a prefetch yields to the load of the process, see :doc:`/content/ref/router`.

``ROUTE_VISIBILITY`` and ``PageBackend.serves_page()``
   Decide which routes the table of a visitor lists, see `Choosing the rows yourself`_ and `Which URLs the router owns`_.

``router_clear(request, reason)``
   Makes a response drop every snapshot and prefetched answer in the browser, the call an authentication flow of the project's own makes, see :doc:`sessions`.

``navigation_rendered``, ``zone_shed``, ``router_cleared``, and ``router_backend_loaded``
   Observe navigations on the server, see :doc:`/content/ref/signals`.

The ``router:*`` events, ``next:navigated``, and ``Next.router.configure()``
   Observe, cancel, or delay a navigation in the browser and replace the focus move and the announcement, see :doc:`browser`.

A lifecycle participant
   Takes part in every page request, navigations included, see :ref:`topics-extending-participants`.

The ``X-Next-Router`` directives and the navigation envelope belong to the closed patch protocol, so a package cannot add a directive of its own and reacts to a navigation through the events above.

Turning the router off
----------------------

``ROUTER["ENABLED"] = False`` turns the router off for the whole project.

.. code-block:: python
   :caption: settings.py

   NEXT_FRAMEWORK = {
       "ROUTER": {"ENABLED": False},
   }

With the router off, composition writes no slot marker, no document carries the ``$router`` payload entry or the layouts block, the router bundle, or Speculation Rules, every link loads as a plain page, and a request that still carries the navigation headers is answered as a plain page.
The checks that read the routed pages, :checkcode:`next.router.E002` and :checkcode:`next.router.W001` to :checkcode:`next.router.W007`, stay silent.
Active links keep working, since the server writes them into the HTML, see :doc:`active-links`.
A settings reload that flips the switch recomposes the page templates, so the slot markers appear or disappear without a restart.

.. toctree::
   :hidden:
   :maxdepth: 1

   layouts
   browser
   prefetch
   sessions
   active-links

.. seealso::

   :doc:`/content/ref/router` for the cut, the digest, the active-link pass, and ``router_clear``.
   :doc:`/content/ref/settings` for the ``ROUTER`` scope.
   :doc:`/content/ref/client` for the router events, attributes, API, and bundles.
   :doc:`/content/topics/layouts` for how layouts compose.
