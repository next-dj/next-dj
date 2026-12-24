.. _ref-views:

Views reference
===============

Module summary
--------------

``next.views`` holds the views the URL router mounts for pages.
It sits above ``next.pages``, ``next.deps``, and ``next.partial``, reaches every feature through the participants of ``next.lifecycle``, and ``next.urls`` mounts its ``page_view`` through the ``page_views_slot`` port.
An application never imports it to serve a page, and a project reaches it to mount a page view by hand or to read how a request was routed.

The page view
-------------

``page_view(page, file_path)`` returns the view of a real or virtual page, or ``None`` for a page with no body.
A ``page.py`` whose import failed keeps a view, so every request to it surfaces the error.
The view is static when the body comes from files and resolving when the module has a ``render()``, and a ``render`` that is a coroutine function makes the view drive the async part of the render on an event loop.
Each view is marked so Django's ``ATOMIC_REQUESTS`` skips it and carries the attributes below.

- ``next_page_path``, the page file form dispatch maps an origin to.
- ``next_protocol``, ``False`` for a page outside the protocol, see :ref:`ref-pages-protocol`.
- ``login_required``, which ``LoginRequiredMiddleware`` reads.
- ``should_append_slash``, which ``CommonMiddleware`` reads, ``False`` for a page outside the protocol.

.. autofunction:: next.views.pages.page_view

.. autofunction:: next.views.pages.unified_view

One request
-----------

A request to a page URL is routed once, then answered as :ref:`internals-request-lifecycle-participants` describes, inside the transaction the method rule or ``page.transaction()`` gives it, see ``TRANSACTIONS`` in :doc:`settings`.

.. list-table::
   :header-rows: 1
   :widths: 16 84

   * - Kind
     - Answer
   * - ``PAGE``
     - The page access check, then the response policy, the render, and a whole response or a stream, see :doc:`/content/topics/boundaries/streaming`.
   * - ``ZONE``
     - The page access check, then the envelope of the zones the request names, see :doc:`/content/topics/partial-rendering/how-it-works`.
   * - ``BOUNDARY``
     - The reload of one client-trip boundary.
       The page access check runs first.
       A reload answers ``GET`` and ``HEAD``, and ``POST`` as well under the ``"body"`` token carrier, and any other method answers 405.
       A request whose ``Sec-Fetch-Site`` is anything but ``same-origin`` answers 403, and the token is redeemed last.
   * - ``NAVIGATE``
     - A navigation of the client router, while ``ROUTER["ENABLED"]`` holds.
   * - ``BARE``
     - Any request to a page outside the protocol, answered as a plain document, see :ref:`ref-pages-protocol`.

A partial request carries ``X-Next-Request: 1``, a header no cross-site form can set without a CORS preflight, so no request from another site reaches a boundary reload.
``next.defer.lifecycle.boundary_token`` reads the token from the configured carrier once and keeps it on ``request.next``.
A reload renders its component against a GET visit of the page URL whose query and body carry no token field, so nothing the component renders echoes it.
A token in the URL counts only beside ``X-Next-Request``, so a link that carries one reloads nothing, and any other page request reads the field as an ordinary query parameter.
``note_purpose`` records on ``request.next`` why the view renders, as ``purpose``, and how much of the page a router prefetch asks for, as ``depth``, see :ref:`ref-request-next`.
:ref:`topics-router-prefetch-visits` says why ``depth`` is no visit counter.

``route_request`` answers a ``RequestKind`` of ``next.requests``, ``page``, ``zone``, ``boundary``, or ``navigate``.
The same vocabulary carries ``bare`` for a page outside the protocol and ``action`` for form action dispatch.
A request with ``X-Next-Request: 1`` takes the most specific kind a participant claims, ``boundary`` before ``zone`` before ``navigate``, and any other request is a ``page``.
``bare_request`` answers ``bare`` for every request to a page outside the protocol and replaces the partial intent of the request with that of a plain one.
``unified_view`` picks one of the two once a page through ``page_classifier``.
The exception is a page whose module, or a ``page.py`` above it, fails to import when the view is built.
Its classifier reads the declaration and picks on every request, see :ref:`ref-pages-protocol`.

.. autoclass:: next.requests.RequestKind
   :no-special-members:

.. autoclass:: next.requests.PrefetchDepth
   :no-special-members:

.. autofunction:: next.views.kinds.note_purpose

.. autofunction:: next.views.kinds.route_request

.. autofunction:: next.views.kinds.bare_request

.. autofunction:: next.views.kinds.page_classifier

.. autofunction:: next.defer.lifecycle.boundary_token

.. _ref-request-next:

The request namespace
~~~~~~~~~~~~~~~~~~~~~

``request.next`` tells a view or a template why next.dj renders the page.
``request.next.purpose`` is the reason, a ``Purpose`` that reads ``document`` for a plain page load, ``navigate`` for a client router navigation, ``prefetch`` for a router prefetch, and ``speculation`` for a browser prefetch.
``request.next.depth`` is how much of the page a router prefetch asks for, ``PrefetchDepth.SHELL`` or, for one sent at the press of a link, ``PrefetchDepth.FULL``, and it is ``None`` on every other request.
``purpose`` is never ``None``, and a namespace ``note_purpose`` never marked answers ``Purpose.DOCUMENT``, the one of a form action and of the page it re-renders included.
Every page view creates the namespace before the page code runs.
A request no next.dj code wrote to, such as the one of a plain Django view that logs nobody in or out, carries no ``request.next`` at all, and reading the attribute there raises ``AttributeError``.
``purpose_of(request)`` and ``depth_of(request)`` read the same two values off any request without creating the namespace, and they answer ``Purpose.DOCUMENT`` and ``None`` for a request that carries none.

``request.next`` is owned by next.dj, and that is a hard requirement.
A project never assigns it.
Any value other than the namespace the framework made, ``None`` included, makes the next framework read of it raise :exc:`~django.core.exceptions.ImproperlyConfigured`.
The read can come from anywhere, a page view, the auth login and logout signals, a middleware, or a plain template that renders a component or reads consent.
The refusal is deliberate, because the framework keeps no tolerance path that would let two owners of one attribute disagree silently.
Keep project state under an attribute with a name of the project's own.

The namespace is not an extension point.
Its other attributes are internal slots, and writing any of them is unsupported.
The class is final and declares ``__slots__``, so it takes no new attribute either.

Threads and deferred jobs that hold the request share the namespace by reference, and the first read creates it without a race.
``copy.copy(request)`` shares the namespace with the original.
A visit made by ``visit_request`` of ``next.pages.visits`` forks it with ``RequestNext.fork()``, so the visit has a namespace of its own that still reaches the same deferred state as the request it came from, see :doc:`pages`.
:ref:`internals-request-namespace` describes the namespace itself.

.. autoclass:: next.requests.Purpose
   :no-special-members:

.. autofunction:: next.requests.purpose_of

.. autofunction:: next.requests.depth_of

Participants
------------

``next.lifecycle`` holds the contract every feature takes part in a page request through and the registry the page view reads.
:doc:`/content/topics/extending` shows a project registering its own, and :ref:`internals-request-lifecycle-participants` defines the terms and the step each point runs at.

.. autoclass:: next.lifecycle.Participant

.. autoclass:: next.lifecycle.Share
   :no-special-members:

.. autoclass:: next.lifecycle.Points
   :no-special-members:

.. autoclass:: next.lifecycle.Gate
   :no-special-members:

.. autoclass:: next.lifecycle.PageFacts
   :no-special-members:

.. autoclass:: next.lifecycle.PageCall

.. autoclass:: next.lifecycle.ResponseSource
   :no-special-members:

.. autofunction:: next.lifecycle.register_participant

.. _ref-views-plan:

The plan of a page
------------------

A view decides once per page which optional request features that page can use, and holds the answer as one ``PagePlan``.
It analyses the template when it builds the plan.
Every participant is asked for its points in a kind of request and method on the first request that needs them, and the plan then holds them.
A safe request for a page whose plan is ``plain`` renders straight, with no deferral block, no error boundary scope, and no async drive, inside only the blocks its points name, so a page no participant takes part in runs the bare render.

.. autoclass:: next.views.plan.PagePlan
   :no-special-members:

.. list-table::
   :header-rows: 1
   :widths: 16 84

   * - Field
     - Decided from
   * - ``links``, ``marks``, ``fragments``
     - The active-link backend, whether the templates of the page can open a container it marks, and whether each container of the page template marks its own output, so the document pass is skipped.
   * - ``plain``
     - No deferral, boundary, or async callable.
   * - ``held``
     - The ``Points`` of each kind by the safety of the method, filled and read through ``points(kind, safe=...)``.
   * - ``defers``, ``guarded``
     - A ``loading.djx`` or an ``error.djx`` in the layout chain, or, for a page that is not inert, a component its template reaches that defers or carries an ``error.djx``.
       Any component of the project counts when the calls cannot be followed, as under ``LAZY_COMPONENT_MODULES``, past a tag of unknown output, or through a ``render()`` of a component or of the page.
   * - ``streams``
     - Whether the layout chain holds a ``loading.djx`` or any component of the project defers, so the payload of the page says a partial may stream.
   * - ``awaits``
     - An async context or metadata callable of the page.
   * - ``layers``
     - Whether the page template or a component it reaches spells ``data-next-layer``, which also holds when the calls cannot be followed.
   * - ``facts``
     - The ``PageFacts`` every participant is asked with.

A template is inert while every node in it is text, a variable without ``safe``, a branching or looping tag of Django, ``{% zone %}`` without a loading skeleton, ``{% has_perm %}``, or one of the layout and asset tags.
A component call, an ``{% include %}``, and any other tag open the template, and so does a ``render()`` body, which is compiled per request.
The active-link pass is skipped only for an inert template that holds no variable and no ``{% now %}``, and whose source spells no container.
Such a template writes nothing but its own source, so the search made once, when the plan is built, answers for every render.
Any variable may carry markup marked safe, so a template that holds one is searched for a container after each render, unless the compiled containers of ``fragments`` mark it, see :doc:`/content/topics/router/active-links`.

The plan is rebuilt when the compiled template changes, or the boundary chain of a page with a ``render()`` body.
It is rebuilt when ``lifecycle.version`` moves, which a registration and every settings change cause.
A ``page.py`` load, a page declaration, a context or metadata registration, a deferral declaration, and a new ``version`` of a component backend rebuild it as well.
Under ``DEBUG`` an edit of a component template the page reaches rebuilds it too.
``blind()`` answers the plan of a page read without its template, open to whatever it may do, which a boundary reload, an async ``render()``, and a module broken at build use.

.. autoclass:: next.views.plan.PagePlans
   :members: of, blind

Transactions of a view
----------------------

A page view, a zone request, and a boundary reload pass the ``RequestKind`` they routed by to the transaction rule.
The kind is ``page``, ``zone``, ``boundary``, ``navigate``, or ``bare``, and form action dispatch passes ``action``.
The access check runs first, then the cross-site and stale-version refusals and the prefetch gate of a navigation, all before the transaction opens, so a refused request opens none.
The transaction then wraps the render and closes once the response object exists, so an exception rolls the work back and a returned response commits it whatever its status.
A streamed page writes its chunks after that, so its deferred jobs run outside the transaction of the view, see :doc:`/content/topics/boundaries/async`.

Checks
------

The ``TRANSACTIONS`` scope, ``page.transaction()``, and ``ATOMIC_REQUESTS`` are checked in ``next.transactions.checks``, see :doc:`system-checks`.

See also
--------

.. seealso::

   :doc:`urls` for the router that mounts the views.
   :doc:`transactions` for ``AtomicOverride`` and the transaction helpers.
   :doc:`pages` for ``page.transaction()`` and the response policy.
