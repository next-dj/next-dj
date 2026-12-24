.. _howto-write-a-page-backend:

Write a page backend
====================

Problem
-------

The file router covers pages that live on disk.
Some URLs live in a database table instead, and they should be served from the same router.

Solution
--------

Subclass ``FilePageBackend`` and override ``generate_urls``.
Call ``super().generate_urls()`` for the file routes, then append one ``URLPattern`` per database row.
Register the subclass through ``PAGE_BACKENDS`` and reload it from a signal receiver when the table changes.

The walkthrough builds a ``landings`` app whose ``Landing`` rows each carry a vanity path such as ``spring-sale/``.
The rows render through one file route, and the backend publishes each vanity path beside it.

Walkthrough
-----------

Render a row from a file route
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The database URLs do not need their own view.
A file route at ``landings/pages/landing/[slug]/page.py`` renders one landing from the captured ``slug``.

.. code-block:: python
   :caption: landings/pages/landing/[slug]/page.py

   from django.shortcuts import get_object_or_404
   from landings.models import Landing

   from next import context, page

   page.public()

   @context("landing")
   def landing(slug: str) -> Landing:
       return get_object_or_404(Landing, slug=slug)

The parameter named ``slug`` receives the URL keyword of the same name, whether the file route captured it or a pattern bound it.

Subclass FilePageBackend
~~~~~~~~~~~~~~~~~~~~~~~~

``PageBackend`` is the abstract base, and its one abstract method is ``generate_urls``.
Subclass ``FilePageBackend`` and extend ``generate_urls``.
The page-tree hooks ``page_roots``, ``components_folder_name``, and ``skip_dir_names`` keep their file-router answers, see :ref:`internals-url-router`.

.. code-block:: python
   :caption: landings/backends.py

   from django.apps import apps
   from django.db.utils import DatabaseError
   from django.urls import URLPattern, URLResolver, path

   from next.conf import next_framework_settings
   from next.urls import FilePageBackend

   class LandingPageBackend(FilePageBackend):
       """File router that also publishes the vanity path of every landing row."""

       def generate_urls(self) -> list[URLPattern | URLResolver]:
           """Return the file routes followed by one pattern per landing."""
           urls = super().generate_urls()
           view = self._landing_view(urls)
           if view is None:
               return urls
           return [*urls, *self._vanity_patterns(view)]

       def _landing_view(
           self, urls: list[URLPattern | URLResolver]
       ) -> URLPattern | None:
           """Return the file pattern that renders a landing by slug."""
           target = next_framework_settings.URL_NAME_TEMPLATE.format(name="landing_slug")
           for url in urls:
               if isinstance(url, URLPattern) and url.name == target:
                   return url
           return None

       def _vanity_patterns(self, view: URLPattern) -> list[URLPattern]:
           """Build one named pattern per landing row."""
           landing_model = apps.get_model("landings", "Landing")
           try:
               rows = list(landing_model.objects.values_list("slug", "vanity_path"))
           except DatabaseError:
               return []
           return [
               path(
                   vanity_path,
                   view.callback,
                   kwargs={"slug": slug},
                   name=f"landing_vanity_{slug}",
               )
               for slug, vanity_path in rows
           ]

The call to ``super().generate_urls()`` keeps every file route intact.
The subclass only adds patterns.

Find the file route view
~~~~~~~~~~~~~~~~~~~~~~~~

``_landing_view`` locates the file route :doc:`URLPattern <django:ref/urls>` by its reverse name, so every row reuses its callback.

The reverse name follows ``URL_NAME_TEMPLATE``, which defaults to ``page_{name}``.
A dynamic segment named ``[slug]`` under ``landing/`` yields the route name ``landing_slug``.
A typed segment such as ``[int:slug]`` yields ``landing_int_slug`` instead, because the converter token survives into the name.

Append one pattern per row
~~~~~~~~~~~~~~~~~~~~~~~~~~

``_vanity_patterns`` reads the rows from the model and builds a :func:`django.urls.path` for each.
Every pattern points at the file route callback and binds a fixed ``slug`` keyword, so the page receives the URL parameter it expects.
It catches ``django.db.utils.DatabaseError`` because the backend can run before migrations have created the table.

The callback carries the page marks of the file route, so the client router treats the vanity URL as a page.
Each pattern gets a unique reverse name of ``landing_vanity_<slug>`` so templates can call :func:`~django.urls.reverse` per row.
Patterns mounted through ``include("next.urls")`` carry the ``next`` application namespace, so the lookup is ``reverse("next:landing_vanity_<slug>")``.
Names a custom backend registers land in the same ``next`` namespace.

Register the backend
~~~~~~~~~~~~~~~~~~~~

List the dotted path of the subclass under ``PAGE_BACKENDS``.
The framework imports the class and hands the whole entry to its constructor, so a file router subclass reads the same ``PAGES_DIR``, ``APP_DIRS``, ``DIRS``, and ``OPTIONS`` keys a plain ``FilePageBackend`` reads.

.. code-block:: python
   :caption: config/settings.py, the NEXT_FRAMEWORK setting

   NEXT_FRAMEWORK = {
       "PAGE_BACKENDS": [
           {
               "BACKEND": "landings.backends.LandingPageBackend",
               "APP_DIRS": True,
               "DIRS": [],
               "PAGES_DIR": "pages",
               "OPTIONS": {
                   "context_processors": [
                       "django.template.context_processors.request",
                   ],
               },
           },
       ],
   }

Register a backend that is not a file router
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A backend that subclasses ``PageBackend`` directly rather than ``FilePageBackend`` takes a shorter entry.

.. code-block:: python
   :caption: config/settings.py, the NEXT_FRAMEWORK setting

   NEXT_FRAMEWORK = {
       "PAGE_BACKENDS": [
           {"BACKEND": "landings.backends.DatabasePageBackend"},
       ],
   }

Every router of the family takes its own entry as the single constructor argument, so a backend that is not a file router defines ``__init__(self, config)`` and reads whatever keys it declares off that mapping.
The entry carries ``BACKEND`` and nothing else, and any other key reports :checkcode:`next.conf.E001`.
A constructor that refuses the entry raises ``TypeError``, which nothing catches, because a backend that does not take its own entry is a bug rather than a misconfigured site.

Reload when the table changes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``generate_urls`` runs once per router build, so a new row stays invisible until the router rebuilds.
Connect a receiver to ``post_save`` and ``post_delete`` and call ``route_manager.reload()``.

.. code-block:: python
   :caption: landings/signals.py

   from django.db.models.signals import post_delete, post_save
   from django.dispatch import receiver
   from landings.models import Landing

   from next.urls import route_manager

   @receiver(post_save, sender=Landing)
   @receiver(post_delete, sender=Landing)
   def reload_router_on_landing_change(**kwargs: object) -> None:
       """Rebuild the URL patterns whenever a landing appears, moves, or disappears."""
       route_manager.reload()

The reload drops the cached backends, rebuilds them from ``PAGE_BACKENDS``, clears the Django URL resolver caches, and emits ``routes_reloaded``.

Test the backend
~~~~~~~~~~~~~~~~

A test saves a row, which the receiver answers with a reload, and asserts that the manager built the subclass and that the vanity name resolves.

.. code-block:: python
   :caption: landings/tests/test_backend.py

   from django.urls import reverse
   from landings.backends import LandingPageBackend
   from landings.models import Landing

   from next.testing import SignalRecorder
   from next.urls.signals import page_backend_loaded, routes_reloaded

   def test_saved_landing_gets_its_vanity_url(db) -> None:
       with SignalRecorder(page_backend_loaded, routes_reloaded) as recorder:
           Landing.objects.create(slug="spring", vanity_path="spring-sale/")

       built = recorder.last_for(page_backend_loaded).kwargs["instance"]
       assert isinstance(built, LandingPageBackend)
       assert recorder.events_for(routes_reloaded)
       assert reverse("next:landing_vanity_spring") == "/spring-sale/"

A suite whose settings do not list the backend wraps the test in ``override_next_settings(PAGE_BACKENDS=[...])`` from ``next.testing``, which rebuilds the routers for the block, see :doc:`/content/topics/testing`.

Verification
------------

Add a ``Landing`` row with the vanity path ``spring-sale/``.
The next request resolves ``/spring-sale/`` and ``reverse("next:landing_vanity_<slug>")`` succeeds without a server restart.

Run ``uv run python manage.py check`` and confirm the backend is registered.

See also
--------

.. seealso::

   :doc:`/content/howto/reload-routes-from-code` for the reload trigger on its own.
   :doc:`/content/topics/file-router` for the file discovery the subclass extends.
   :doc:`/content/internals/url-router` for the manager internals and the ``RouteAccess`` port that builds one router from an entry.
