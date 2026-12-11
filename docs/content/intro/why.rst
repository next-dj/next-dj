.. _intro-why:

Who next.dj is for
==================

This page helps a team decide whether next.dj fits its project before anyone installs it.
It names the projects the framework serves, the ones it does not, what adopting it gives up, and one feature built three ways.

.. contents::
   :local:
   :depth: 1

.. _intro-why-fits:

Where it fits
-------------

- A Django team that wants an interactive site, with forms that validate in place, lists that filter as the visitor types, live updates, and slow widgets, without a separate frontend stack.
- A project that already runs on Django and keeps its models, migrations, admin, and auth, adopting the framework one section at a time, see :doc:`/content/howto/adopt-in-an-existing-project`.
  The Django admin keeps working beside the pages, see :doc:`/content/howto/integrate-django-admin`.
- A content or marketing site that needs page metadata, a sitemap, a robots file, and third-party scripts behind consent, see :doc:`/content/topics/seo/index` and :doc:`/content/topics/scripts/index`.
- A product that serves several tenants or teams from one codebase, where one ``scope`` dependency decides which rows a request may see, see :doc:`/content/howto/scope-requests-per-tenant`.
  A UI kit shared across several projects and teams follows :doc:`/content/topics/multi-project`.
- A product that gates pages and components behind feature flags, where one dependency hands every page context, render function, and component the resolved flag as a plain parameter, see :doc:`/content/howto/resolve-feature-flags-with-di`.
- A team of Django developers that owns the whole product, with no separate frontend team and no API contract negotiated between two codebases.

The team learns a few conventions on top of Django.
They are the file layout of :doc:`/content/topics/file-router`, dependency injection by parameter name, and ``.djx`` files, which are Django templates with framework tags.
The Notes tutorial introduces each of them, starting at :doc:`tutorial01`.

.. _intro-why-does-not-fit:

Where it does not fit
---------------------

- An application whose state lives in the browser, such as an offline-first app, a rich document editor, or a drawing canvas, since a boundary delivers server-rendered HTML and hydrates no client component.
  The framework still hosts such a widget as an island, see :doc:`/content/topics/partial-rendering/framework-islands`.
- An API-first backend whose clients are mobile apps or another frontend, since next.dj renders HTML pages and leaves JSON APIs to Django and its ecosystem.
- A backend that is not a Django project.
- A team that needs a frozen API and a long-term support line, since the distribution is Alpha and a release may break the public API, see :doc:`/content/misc/project-status`.
- A request path built on ``async def`` form handlers, since action handlers and form hooks are synchronous, see :doc:`limitations`.

:ref:`topics-partial-rendering-comparison` names the cases where htmx, Turbo, or Django Unicorn fits better than zones and the client router.

What adopting it gives up
-------------------------

Each item names the cost, and the linked section states it in full.

- Block overrides across the layout chain, see :ref:`misc-design-philosophy-layouts`.
- A rename that leaves the URL alone, see :ref:`misc-design-philosophy-filesystem`.
- A request cycle written by hand, since the framework owns the page view and a plain Django view stays available beside it.
- Dependency injection outside a request, see :ref:`intro-limitations-di`.
- A free exit, see :ref:`misc-design-philosophy-lock-in`.

A plain site deploys like any Django project, and :ref:`deployment-adds` lists what streams, realtime, and several processes add.

.. _intro-why-one-feature:

One feature, three ways
-----------------------

The feature is the index of the Notes tutorial.
It holds a create form that shows its errors in place, a list that shows a new note without a reload, and a slow summary block with a loading state and an error state, all behind a login.
The table below builds it with plain Django views and htmx, and the next table builds it with an API and a client framework.
The next.dj column is the code :doc:`tutorial06` and :doc:`tutorial07` end with, and the checkpoints of those parts print every file of it, so each row can be checked against the code.

.. list-table::
   :header-rows: 1
   :widths: 22 39 39

   * - Piece of work
     - Django with htmx
     - next.dj
   * - URL entries
     - One for each view, the index, the create endpoint, and the summary
     - None beyond the single ``include("next.urls")`` of the project
   * - Views
     - Three view functions
     - None, the page is a ``page.py`` of ``@context`` functions
   * - Templates
     - The page, a list fragment, a form fragment, a summary fragment, and an error fragment
     - The page ``template.djx``, and ``component.djx``, ``loading.djx``, and ``error.djx`` in the summary folder
   * - Errors shown in place
     - The create view renders the form fragment with its errors for htmx and the full page otherwise
     - The default re-render of the action, with no code
   * - The list after a create
     - ``hx-target`` and ``hx-swap`` on the form and a branch on the ``HX-Request`` header in the create view
     - An ``on_valid`` that returns a morph of the ``note-list`` zone for a partial request
   * - The slow block
     - A placeholder with ``hx-get`` and ``hx-trigger="load"`` that costs a second request
     - A ``loading.djx``, filled in the same response
   * - A failure of the block
     - A ``try`` and ``except`` in the summary view that returns the error fragment
     - An ``error.djx``
   * - The login
     - A decorator on each of the three views
     - One ``page.login_required(inherit=True)`` and ``Meta.login_required`` on the form
   * - JavaScript off
     - Works where every view also answers the plain request
     - The same markup falls back to the full page cycle

:doc:`/content/topics/boundaries/compared` sets the slow block beside htmx, Turbo, Next.js, and LiveView in more detail.

.. _intro-why-api-and-client:

With an API and a client framework
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The alternative the mission of next.dj names is a JSON API on Django with a React or Vue client.
The table builds the same Notes index that way, with Django REST framework on the server.

.. list-table::
   :header-rows: 1
   :widths: 22 39 39

   * - Piece of work
     - Django REST framework with React or Vue
     - next.dj
   * - URL entries
     - An API route for the list, the create endpoint, and the summary, and a route in the client router
     - None beyond the single ``include("next.urls")`` of the project
   * - Server code
     - A serializer for the note and an API view for each endpoint
     - ``@context`` functions and one form class
   * - Client code
     - Components for the page, the list, the form, and the summary, each with its own loading and error state
     - None, the templates of the table above
   * - Errors shown in place
     - The API returns the serializer errors as JSON, and the client maps them onto its form fields
     - The default re-render of the action, with no code
   * - The list after a create
     - The client updates its store or fetches the list again
     - A morph of the ``note-list`` zone
   * - The login
     - Permission classes on each API view and a route guard in the client, the same rule written twice
     - One ``page.login_required(inherit=True)`` and ``Meta.login_required`` on the form
   * - Build and deploy
     - A JavaScript toolchain, a bundle, and its dependency tree beside the Django deployment
     - The Django deployment alone, since the client runtime ships prebuilt in the package
   * - JavaScript off
     - Nothing renders without a separate server-rendered fallback
     - The same markup falls back to the full page cycle

:doc:`/content/howto/replace-a-react-screen-with-pages-and-zones` moves one such screen and its endpoint over, with a rollback.

.. _intro-why-one-rule:

One access rule behind every entry
----------------------------------

A page declares its access once, and every way of reaching that page asks the same rule and the same guard steps.

- A visit and a client router navigation run the same page view.
- A form action posted from the page, a zone request, and the reload of a client-trip boundary ask the admission of the page first.
- A realtime stream is a response of a guarded page, so the page guard is its first gate.

An extra endpoint therefore carries no copy of the check that can drift, see :doc:`/content/topics/access`.

.. _intro-why-compared:

Compared with the alternatives
------------------------------

Each comparison below sets one mechanism beside the tools a Django team already weighs.

- :ref:`topics-partial-rendering-comparison` compares zones and the client router with htmx, Turbo, and Django Unicorn.
- :doc:`/content/topics/boundaries/compared` compares deferred boundaries with htmx, Turbo, Next.js, and LiveView.
- :ref:`components-comparison` compares components with django-components, django-cotton, and slippers.
- :ref:`topics-realtime-channels` compares realtime topics with Django Channels.
- :doc:`/content/howto/move-from-django-formtools` maps ``FormWizard`` onto django-formtools.

See also
--------

.. seealso::

   :doc:`overview` for the mental model behind each mechanism.
   :doc:`from-django` for the Django idiom each mechanism replaces.
   :doc:`limitations` for the boundaries the framework draws.
